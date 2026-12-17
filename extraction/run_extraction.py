"""LLM extraction on this machine (replaces the old Kaggle notebook, kaggle_old/).

Reads every {platform}_{date}_{hhmmss}.parquet (+ .json metadata) the processors
wrote to extraction_to_process/, checks relevance, extracts the job fields with a
local GGUF model through llama-cpp-python, and writes the result with the same
name to extraction_results/result_data/. orchestration/finalize.py takes it from there.

An input file is removed once its result is written, so a file that failed is
tried again by the next run.

Logs go to logs/<run>/extraction/{platform}.log and extraction.log.

Setup (once, in the project venv; prebuilt CUDA wheel, no compiler or CUDA Toolkit needed):
    pip install llama-cpp-python --only-binary llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cu124
    pip install json_repair "nvidia-cuda-runtime-cu12==12.4.*" "nvidia-cublas-cu12==12.4.*"
Then set MODEL_PATH below to a .gguf file.

Run on its own:  python extraction/run_extraction.py
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
from jinja2.sandbox import ImmutableSandboxedEnvironment
from json_repair import repair_json

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from shared import transform_utils as tu
from shared.log_utils import get_run_log_dir


# paths
DATA_DIR = REPO_ROOT / "extraction_to_process"
TAXONOMY_DIR = REPO_ROOT / "shared"
RESULT_DIR = REPO_ROOT / "extraction_results" / "result_data"

# model: a .gguf file, e.g. a Qwen3-8B Q4_K_M (~5 GB) fits the RTX 3060 12 GB
MODEL_PATH = ""

MAX_RETRIES = 3

MAX_MODEL_LEN = 32768  # context window: input_token + output_token <= MAX_MODEL_LEN
MAX_OUTPUT_TOKENS = 8192
N_GPU_LAYERS = -1  # -1 = the whole model on the GPU
N_BATCH = 512  # prompt tokens read per step
# the KV cache in 8 bit takes half the VRAM of 16 bit: ~2.4 GB instead of ~4.8 GB at 32k for an 8B model
KV_CACHE_Q8 = True

BATCH_SIZE = 1  # number of data rows injected into one prompt


def add_cuda_dlls_to_path() -> None:
    """The llama-cpp-python CUDA wheel does not ship the CUDA runtime, and this
    machine has no CUDA Toolkit: the DLLs come from the pip packages
    nvidia-cuda-runtime-cu12 and nvidia-cublas-cu12. llama_cpp loads its DLLs
    through PATH, so their folders are put in front of it."""
    nvidia_dir = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    dll_dirs = [str(d) for d in nvidia_dir.glob("*/bin") if d.is_dir()]
    if dll_dirs:
        os.environ["PATH"] = os.pathsep.join(dll_dirs + [os.environ.get("PATH", "")])


# llama.cpp model wrapper

class LocalLlamaPool:
    """One GGUF model on the GPU. llama-cpp-python runs one prompt at a time, so
    generate_batch() goes through the prompts in order. Consecutive prompts that
    start with the same text reuse its cached tokens."""

    def __init__(self, model_path: str, log: logging.Logger, name: str = "local"):
        add_cuda_dlls_to_path()
        from llama_cpp import Llama
        import llama_cpp

        self.name = name
        self.log = log
        self.max_model_len = MAX_MODEL_LEN
        self.max_output_tokens = MAX_OUTPUT_TOKENS

        kv_kwargs = {}
        if KV_CACHE_Q8:
            kv_kwargs = {"type_k": llama_cpp.GGML_TYPE_Q8_0, "type_v": llama_cpp.GGML_TYPE_Q8_0}

        self.log.info(
            f"Loading local model '{model_path}' with llama.cpp "
            f"(n_ctx={MAX_MODEL_LEN}, n_gpu_layers={N_GPU_LAYERS}, kv_cache_q8={KV_CACHE_Q8})"
        )
        try:
            self.llm = Llama(
                model_path=model_path,
                n_ctx=MAX_MODEL_LEN,
                n_gpu_layers=N_GPU_LAYERS,
                n_batch=N_BATCH,
                flash_attn=True,  # needed for a quantized KV cache
                verbose=False,
                **kv_kwargs,
            )
        except Exception:
            self.log.error("llama.cpp init failed", exc_info=True)
            raise

        self._chat_template = self._load_chat_template()
        self.log.info(f"Model '{model_path}' loaded and ready")

    def _load_chat_template(self):
        """The chat template stored in the GGUF file. Rendered here instead of
        through llama-cpp-python's chat formatter, which cannot pass enable_thinking."""
        source = self.llm.metadata.get("tokenizer.chat_template")
        if not source:
            raise ValueError("The GGUF file has no tokenizer.chat_template")

        def raise_exception(message):
            raise ValueError(message)

        env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True)
        env.globals["raise_exception"] = raise_exception
        return env.from_string(source)

    def _token_text(self, token_id: int) -> str:
        if token_id < 0:
            return ""
        return self.llm.detokenize([token_id], special=True).decode("utf-8", errors="ignore")

    def format_prompt(self, prompt: str, enable_thinking: bool = False) -> str:
        return self._chat_template.render(
            messages=[{"role": "user", "content": prompt}],
            add_generation_prompt=True,
            enable_thinking=enable_thinking,
            bos_token=self._token_text(self.llm.token_bos()),
            eos_token=self._token_text(self.llm.token_eos()),
        )

    def _tokenize(self, text: str) -> list[int]:
        return self.llm.tokenize(text.encode("utf-8"), add_bos=False, special=True)

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        return len(self._tokenize(text))

    def count_chat_input_tokens(self, prompt: str, enable_thinking: bool = False) -> int:
        """Count the prompt's tokens after the chat template is applied."""
        if not prompt:
            return 0
        return self.count_tokens(self.format_prompt(prompt, enable_thinking))

    def generate(
        self,
        prompt: str,
        temperature: float = 0.1,
        json_schema: Optional[dict] = None,
        enable_thinking: bool = False,
    ) -> str:
        """Send one prompt to the model. With json_schema the output is forced to
        follow it (guided decoding through a llama.cpp grammar)."""
        from llama_cpp import LlamaGrammar

        formatted = self.format_prompt(prompt, enable_thinking)
        prompt_tokens = self.count_tokens(formatted)
        grammar = LlamaGrammar.from_json_schema(json.dumps(json_schema), verbose=False) if json_schema else None

        output = self.llm.create_completion(
            prompt=formatted,
            max_tokens=max(1, min(self.max_output_tokens, self.max_model_len - prompt_tokens)),
            temperature=temperature,
            top_p=0.8,  # only the top 80% of probability mass is considered for the next token
            top_k=20,  # only the 20 most likely tokens are considered
            min_p=0.0,
            repeat_penalty=1.1,  # guards against small-model token-repeat loops
            frequency_penalty=0.3,  # penalizes tokens that already appeared in the output
            grammar=grammar,
        )
        text = output["choices"][0]["text"].strip()
        if not text:
            raise ValueError("Empty generation")
        return text

    def generate_batch(
        self,
        prompts: list[str],
        temperature: float = 0.1,
        json_schemas: Optional[list[Optional[dict]]] = None,
        enable_thinking: bool = False,
    ) -> list[str]:
        """Answer every prompt in order. A prompt that fails returns "", the
        callers retry those."""
        if json_schemas is not None and len(json_schemas) != len(prompts):
            raise ValueError("json_schemas list must be of same length with prompt list")

        results = []
        for i, prompt in enumerate(prompts):
            schema = json_schemas[i] if json_schemas is not None else None
            try:
                results.append(self.generate(prompt, temperature, schema, enable_thinking))
            except Exception as exc:
                self.log.warning(f"{self.name}: prompt {i + 1}/{len(prompts)} failed: {exc}")
                results.append("")
        return results

    def close(self) -> None:
        self.llm.close()


def load_model(log: logging.Logger) -> LocalLlamaPool:
    if not MODEL_PATH:
        raise ValueError("MODEL_PATH is empty: set it to a .gguf file in extraction/run_extraction.py")
    if not Path(MODEL_PATH).is_file():
        raise FileNotFoundError(f"MODEL_PATH does not exist: {MODEL_PATH}")
    return LocalLlamaPool(MODEL_PATH, log)


# helpers

def too_long_input_prompt(pool, prompt_tokens: int) -> bool:
    safe_input_window = max(pool.max_model_len - pool.max_output_tokens, 0)
    return prompt_tokens > safe_input_window


def format_duration(seconds: Optional[float]) -> str:
    """Human-readable duration for logs."""
    if seconds is None:
        return "n/a"
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def setup_extraction_log(name: str) -> logging.Logger:
    """logs/<run>/extraction/{name}.log, same line format as the process logs."""
    log = logging.getLogger(f"extraction.{name}")
    log.setLevel(logging.INFO)

    if not log.handlers:
        formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

        file_handler = logging.FileHandler(get_run_log_dir("extraction") / f"{name}.log", encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)

        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        log.addHandler(stream_handler)

        log.propagate = False

    return log


def log_batch_progress(log, stage, batch_num, total_batches, prompt_tokens, output_tokens, stage_started, batch_started) -> None:
    batch_elapsed = time.time() - batch_started
    stage_elapsed = time.time() - stage_started
    avg_per_batch = stage_elapsed / max(batch_num, 1)
    eta_remaining = avg_per_batch * max(total_batches - batch_num, 0)

    log.info(
        f"{stage} batch {batch_num}/{total_batches} done | "
        f"prompt_tokens={prompt_tokens:,} | output_tokens={output_tokens:,} | "
        f"batch_time={format_duration(batch_elapsed)} | "
        f"avg_batch_time={format_duration(avg_per_batch)} | "
        f"eta_remaining={format_duration(eta_remaining)}"
    )


# relevance check

def run_relevance_batches(pool, df, todo_indices, meta: dict, log):
    """Always check 1 row at a time."""
    # meta is the json config of each platform (llm_fields, check_job_relevance, context, etc.)
    check_job_relevance = meta["check_job_relevance"]
    engine_batch_size = max(1, len(todo_indices))
    relevance_map, job_relevance_map = {}, {}
    total_groups = math.ceil(len(todo_indices) / engine_batch_size) if todo_indices else 0
    stage_started = time.time()

    log.info(f"Relevance: {len(todo_indices)} rows | 1 row/prompt | {total_groups} engine calls")

    for group_num, chunk_start in enumerate(range(0, len(todo_indices), engine_batch_size), 1):
        group_started = time.time()
        chunk_idx = todo_indices[chunk_start : chunk_start + engine_batch_size]

        row_data = {}  # idx -> (profile, prompt, prompt_tokens)
        ready_idx = []  # prompts ready to be sent to the model (not too long)
        for idx in chunk_idx:
            profile = tu.build_profiles([idx], df, meta["config"]["context"], meta["llm_fields"], log)
            prompt = tu.build_relevance_prompt(profile, check_job_relevance)
            prompt_tokens = pool.count_chat_input_tokens(prompt, enable_thinking=True)
            row_data[idx] = (profile, prompt, prompt_tokens)
            if too_long_input_prompt(pool, prompt_tokens):
                log.error(f"Relevance idx={idx}: prompt length={prompt_tokens} exceeds model's context")
                job_relevance_map[idx] = False
                relevance_map[idx] = False
            else:
                ready_idx.append(idx)

        total_prompt_tokens = sum(row_data[i][2] for i in ready_idx)
        total_output_tokens = 0
        pending = ready_idx

        for attempt in range(MAX_RETRIES):
            if not pending:
                break
            prompts = [row_data[i][1] for i in pending]
            # attempt 1 stays near-deterministic (0.1); later attempts need to diverge
            # from a stuck/looping completion, which the same low temperature will not do
            retry_temperature = min(0.1 + 0.3 * attempt, 0.8)
            raw_responses = pool.generate_batch(prompts, temperature=retry_temperature, enable_thinking=True)

            still_pending = []
            for idx, raw in zip(pending, raw_responses):
                profile = row_data[idx][0]
                if not raw:  # the model failed on this profile, retry it in the next attempt
                    still_pending.append(idx)
                    continue
                total_output_tokens += pool.count_tokens(raw)
                try:
                    flags = tu.parse_relevance_response(raw, len(profile), check_job_relevance, log)
                    flag = flags[0]
                    job_relevance_map[idx] = flag["is_job_relevant"]
                    relevance_map[idx] = flag["is_job_relevant"] and flag["is_data_relevant"]
                except Exception as exc:
                    log.warning(
                        f"Relevance idx={idx}: error parsing relevance response (attempt {attempt + 1}/{MAX_RETRIES}): {exc}"
                    )
                    still_pending.append(idx)

            pending = still_pending

        for idx in pending:
            log.error(f"Relevance idx={idx}: max retry reached, marked as not relevant")
            job_relevance_map[idx] = False
            relevance_map[idx] = False

        log_batch_progress(
            log, "Relevance check", group_num, total_groups,
            total_prompt_tokens, total_output_tokens, stage_started, group_started,
        )

    return relevance_map, job_relevance_map


# extraction

def chunk_rows(rows, size):
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


# data types of the columns, for building the guided decoding schema
ENUM_FIELDS = {
    "employment_type": ["Full-time", "Part-time", "Contract", "Internship", "Freelance"],
    "seniority_level": ["Intern", "Junior", "Mid Level", "Senior", "Manager"],
    "education_level": [
        "High School",
        "Associate Degree",
        "Bachelor's Degree",
        "Master's Degree",
        "Doctorate",
        "Not Required",
    ],
    "work_type": ["On-site", "Remote", "Hybrid"],
    "salary_currency": ["VND", "USD"],
    "salary_unit_text": ["Hour", "Day", "Week", "Month", "Year", "Project"],
    "keyword": [
        "Data Analytics",
        "Business Intelligence",
        "Data Engineering",
        "Data Architect",
        "Data Science",
        "Machine Learning",
        "MLOps",
        "AI Specialist",
    ],
}
NULLABLE_STRING_FIELDS = {
    "benefits",
    "min_salary",
    "max_salary",
    "due_date",
    "company_name",
    "min_experience",
    "max_experience",
}

EMBEDDED_SUBFIELDS = {"skill_category", "proficiency_level", "industry_category"}


def _field_schema(field: str) -> dict:
    if field == "is_salary_negotiable":
        return {"type": "boolean"}
    if field == "city_name":
        return {"anyOf": [{"type": "string", "enum": tu.city_name_enum}, {"type": "null"}]}
    if field in ENUM_FIELDS:
        return {"type": "string", "enum": ENUM_FIELDS[field]}
    if field == "skills":
        return {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "category": {"type": "string", "enum": tu.skill_category_enum},
                    "proficiency": {"type": "string", "enum": tu.skill_proficiency_enum},
                },
                "required": ["name", "category", "proficiency"],
                "additionalProperties": False,
            },
        }
    if field == "industries":
        return {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "category": {"type": "string", "enum": tu.industry_category_enum},
                },
                "required": ["name", "category"],
                "additionalProperties": False,
            },
        }
    # nullable strings, and any field not modeled above: accept string or null
    # rather than guessing a stricter type that might reject valid data
    return {"anyOf": [{"type": "string"}, {"type": "null"}]}


def build_extract_json_schema(llm_fields: list[str], n: int) -> dict:
    """Schema for guided decoding: an array of exactly n result objects."""
    model_facing_fields = [f for f in llm_fields if f not in EMBEDDED_SUBFIELDS]
    item_schema = {
        "type": "object",
        "properties": {f: _field_schema(f) for f in model_facing_fields},
        "required": model_facing_fields,
        "additionalProperties": False,
    }
    return {"type": "array", "items": item_schema, "minItems": n, "maxItems": n}


LIST_FIELDS = {"city_name", "skills", "skill_category", "proficiency_level"}


def _clean_scalar(field, value):
    """Force a model value to the single type its column uses. The first attempt
    runs without guided decoding, so the model can return 3 instead of "3" or
    ["Hybrid"] instead of "Hybrid", and pyarrow cannot write mixed columns."""
    if isinstance(value, dict):
        return None
    if isinstance(value, list):
        items = [v for v in value if v is not None and not isinstance(v, (list, dict))]
        if not items:
            return None
        value = ", ".join(str(v) for v in items) if field == "benefits" else items[0]
    if field == "is_salary_disclosed":
        if isinstance(value, str):
            return {"true": True, "false": False}.get(value.strip().lower())
        return value if isinstance(value, bool) else None
    return None if value is None else str(value)


def run_extraction_batches(pool, df_todo, relevant_indices, meta, log, skills_names, industries_names):
    llm_fields = meta["llm_fields"]
    fill_null_fields = set(meta["config"]["fill_null"])

    rows_per_prompt = max(1, int(meta.get("rows_per_extraction_prompt", BATCH_SIZE)))
    prompt_groups = [tuple(group) for group in chunk_rows(relevant_indices, rows_per_prompt)]

    engine_batch_size = max(1, len(prompt_groups))
    total_groups = math.ceil(len(prompt_groups) / engine_batch_size) if prompt_groups else 0
    stage_started = time.time()

    log.info(
        f"Extraction: {len(relevant_indices)} rows | {rows_per_prompt} rows/prompt | "
        f"{len(prompt_groups)} prompts | total {total_groups} engine calls"
    )

    def write_result(idx, result: dict):
        has_error = bool(result.get("error_log"))
        for field, value in result.items():
            if field not in df_todo.columns:
                df_todo[field] = None
            # crawled value wins, the model only fills empty cells
            if field in fill_null_fields and tu.has_value(df_todo.at[idx, field]):
                continue
            if field not in LIST_FIELDS:
                value = _clean_scalar(field, value)
            if df_todo[field].dtype != object:
                df_todo[field] = df_todo[field].astype(object)
            df_todo.at[idx, field] = value
        df_todo.at[idx, "is_data_relevant"] = True
        df_todo.at[idx, "is_processed"] = not has_error
        df_todo.at[idx, "extracted_at"] = pd.Timestamp.now(tz="Asia/Ho_Chi_Minh")

    for group_num, chunk_start in enumerate(range(0, len(prompt_groups), engine_batch_size), 1):
        group_started = time.time()
        engine_groups = prompt_groups[chunk_start : chunk_start + engine_batch_size]

        row_data = {}
        ready_groups = []

        for idx_group in engine_groups:
            profiles = tu.build_profiles(list(idx_group), df_todo, meta["config"]["context"], llm_fields, log)
            if not profiles:
                for idx in idx_group:
                    write_result(idx, {**{f: None for f in llm_fields}, "error_log": "profile build failed"})
                continue

            prompt = tu.build_extract_prompt(profiles, llm_fields, skills_names, industries_names, log)
            prompt_tokens = pool.count_chat_input_tokens(prompt)

            schema = build_extract_json_schema(llm_fields, len(profiles))
            row_data[idx_group] = (profiles, prompt, prompt_tokens, schema)

            if too_long_input_prompt(pool, prompt_tokens):
                log.error(f"Extraction idx={idx_group}: prompt length={prompt_tokens} exceeds model's context")
                for profile in profiles:
                    write_result(
                        profile["idx"],
                        {**{f: None for f in llm_fields}, "error_log": "prompt exceeds context window"},
                    )
            else:
                ready_groups.append(idx_group)

        total_prompt_tokens = sum(row_data[g][2] for g in ready_groups)
        total_output_tokens = 0
        pending = ready_groups

        for attempt in range(MAX_RETRIES):
            if not pending:
                break

            prompts = [row_data[g][1] for g in pending]
            # no guided decoding in the first attempt, it is faster
            if attempt == 0:
                schemas = None
                log.info(
                    f"Extraction group_num={group_num}: attempt 1/{MAX_RETRIES} -- "
                    f"{len(pending)} prompts with no guided decoding"
                )
            else:
                schemas = [row_data[g][3] for g in pending]
                log.warning(
                    f"Extraction group_num={group_num}: attempt {attempt + 1}/{MAX_RETRIES} -- "
                    f"{len(pending)} prompts with guided decoding"
                )
            # at temperature=0.1 a retry of a group that fell into a repetition loop
            # reproduces the same loop; a higher temperature lets it diverge
            retry_temperature = min(0.1 + 0.3 * attempt, 0.8)
            raw_responses = pool.generate_batch(prompts, temperature=retry_temperature, json_schemas=schemas)

            still_pending = []
            for idx_group, raw in zip(pending, raw_responses):
                profiles = row_data[idx_group][0]
                total_output_tokens += pool.count_tokens(raw)

                results, error = tu.parse_extract_response(raw, len(profiles), llm_fields, log)

                if error == "empty":
                    log.warning(f"Extraction group idx: {idx_group} returns with empty response, added to retry queue.")
                    still_pending.append(idx_group)
                    continue

                elif error == "malformed" or error == "invalid":
                    try:
                        results, error = tu.parse_extract_response(repair_json(raw), len(profiles), llm_fields, log)
                        if not results:
                            log.warning(
                                f"Extraction group idx: {idx_group} - both json_repair and parse_extract_response "
                                "return None, added to retry queue."
                            )
                            still_pending.append(idx_group)
                            continue
                        log.info(
                            f"Extraction group={idx_group}: malformed JSON array fixed by json_repair "
                            f"(attempt {attempt + 1}/{MAX_RETRIES})"
                        )
                    except Exception as exc:
                        log.error(f"Unknown error: {exc} for extract response: {results}")
                        still_pending.append(idx_group)
                        continue

                for profile, result in zip(profiles, results):
                    write_result(profile["idx"], result)

            pending = still_pending

        for idx_group in pending:
            log.error(f"Extraction group={idx_group}: max retry reached, marked as errors")
            profiles = row_data.get(idx_group, ([], "", 0, None))[0]
            fallback_indices = [p["idx"] for p in profiles] or list(idx_group)
            for idx in fallback_indices:
                write_result(idx, {**{f: None for f in llm_fields}, "error_log": "max retries exceeded"})

        log_batch_progress(
            log, "Extraction", group_num, total_groups,
            total_prompt_tokens, total_output_tokens, stage_started, group_started,
        )

    return df_todo


# parquet output

def _strip_lone_surrogates(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")


def _sanitize_value(value):
    """Recursively clean string values in list columns."""
    if isinstance(value, str):
        return _strip_lone_surrogates(value)
    if isinstance(value, list):
        return [_sanitize_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    return value


def _city_to_list(value):
    """Turn a city_name value into a list of cities, or None if there is no city.
    Crawled values can be arrays while the model returns a plain string."""
    if isinstance(value, str):
        # handles "Hanoi", "Hanoi, Da Nang" and "['Hanoi']"
        cities = re.split(r"[,\[\]'\"]+", value)
    elif isinstance(value, (list, tuple, np.ndarray)):
        cities = list(value)
    else:
        return None
    cities = [c.strip() for c in cities if isinstance(c, str) and c.strip()]
    return cities or None


def sanitize_dataframe_for_parquet(df: pd.DataFrame) -> pd.DataFrame:
    """Clean strings in all columns and make city_name a list in every row."""
    # pyarrow cannot write a column that mixes lists and strings
    if "city_name" in df.columns:
        df["city_name"] = df["city_name"].map(_city_to_list).astype(object)
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].map(_sanitize_value)
    return df


def process_file(pool, parquet_path: Path, skills_names, industries_names):
    meta_path = parquet_path.with_suffix(".json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    platform = meta["platform"]
    log = setup_extraction_log(platform)
    pool.log = log
    log.info(f"Starting extraction for {platform}, date {meta['target_date']} ({parquet_path.name})")

    df = pd.read_parquet(parquet_path)
    df = tu.normalize_output_schema(df)

    # relevance check on every row (each input file is a fresh pass)
    todo_indices = df.index.tolist()
    relevance_map, job_relevance_map = run_relevance_batches(pool, df, todo_indices, meta, log)

    for idx in todo_indices:
        if meta["check_job_relevance"]:
            df.at[idx, "is_job_relevant"] = job_relevance_map.get(idx, True)
        if not relevance_map.get(idx, True):
            df.at[idx, "is_data_relevant"] = False
            df.at[idx, "is_processed"] = True  # skipped, not retried

    relevant_indices = [i for i in todo_indices if relevance_map.get(i, True)]
    log.info(f"Relevance done: {len(relevant_indices)} relevant, {len(todo_indices) - len(relevant_indices)} skipped")

    if relevant_indices:
        df_todo = df.loc[relevant_indices].copy()
        df_todo = run_extraction_batches(pool, df_todo, relevant_indices, meta, log, skills_names, industries_names)
        df.update(df_todo)

    df = tu.normalize_output_schema(df)
    df = sanitize_dataframe_for_parquet(df)
    # same name as the input ({platform}_{date}_{hhmmss}), finalize reads the run time from it
    out_path = RESULT_DIR / parquet_path.name
    df.to_parquet(out_path, index=False)
    log.info(f"Saved {len(df)} rows to {out_path}")

    # the result is written, so the input is not processed again
    parquet_path.unlink()
    meta_path.unlink(missing_ok=True)


def main() -> int:
    log = setup_extraction_log("extraction")
    RESULT_DIR.mkdir(parents=True, exist_ok=True)

    parquet_files = sorted(DATA_DIR.glob("*.parquet"))
    log.info(f"Found {len(parquet_files)} files to process in {DATA_DIR}")
    if not parquet_files:
        return 0

    started = time.time()
    pool = load_model(log)
    failed = []
    try:
        skills_names = tu.load_confirmed_canonical_names(TAXONOMY_DIR / "skills_taxonomy.json", "skills", log)
        industries_names = tu.load_confirmed_canonical_names(
            TAXONOMY_DIR / "industries_taxonomy.json", "industries", log
        )
        for parquet_path in parquet_files:
            try:
                process_file(pool, parquet_path, skills_names, industries_names)
            except Exception:
                # the input stays in extraction_to_process/ and is tried again next run
                log.error(f"Extraction failed for {parquet_path.name}", exc_info=True)
                failed.append(parquet_path.name)
            finally:
                pool.log = log
    finally:
        pool.close()

    log.info(
        f"Extraction finished in {format_duration(time.time() - started)}: "
        f"{len(parquet_files) - len(failed)} files done, {len(failed)} failed {failed if failed else ''}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
