"""LLM extraction on this machine (replaces the old Kaggle notebook, kaggle_old/).

Reads every {platform}_{date}_{hhmmss}.parquet (+ .json metadata) the processors
wrote to extraction_to_process/, checks relevance, extracts the job fields with a
local GGUF model, checks the salaries (extraction/salary_check.py), and writes the
result with the same name to extraction_results/result_data/.
orchestration/finalize.py takes it from there.

The model runs in llama-server, the official Windows CUDA build of llama.cpp
(LLAMA_SERVER_DIR). This script starts it on 127.0.0.1 only, sends the prompts
to it, and stops it at the end, which frees the VRAM. The server answers
N_PARALLEL prompts at the same time.
(The prebuilt llama-cpp-python CUDA wheel needs AVX-512, which the Ryzen 5 5500
does not have; llama-server picks the right CPU build at start-up.)

An input file is removed once its result is written, so a file that failed is
tried again by the next run.

Logs go to logs/<run>/extraction/{platform}.log and extraction.log; the server's
own output goes to llama-server.txt in the same folder.

Setup: unzip llama-<build>-bin-win-cuda-12.4-x64.zip and
cudart-llama-bin-win-cuda-12.4-x64.zip from https://github.com/ggml-org/llama.cpp/releases
into LLAMA_SERVER_DIR, and put a .gguf file at MODEL_PATH.

Run on its own:  python extraction/run_extraction.py
"""
from __future__ import annotations

import json
import logging
import math
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests
from json_repair import repair_json

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from extraction.salary_check import check_salaries
from shared import transform_utils as tu
from shared.log_utils import get_run_log_dir


# paths
DATA_DIR = REPO_ROOT / "extraction_to_process"
TAXONOMY_DIR = REPO_ROOT / "shared"
RESULT_DIR = REPO_ROOT / "extraction_results" / "result_data"

# Qwen/Qwen3-8B-GGUF on Hugging Face (~5 GB)
MODEL_PATH = r"F:\models\qwen3-8b-gguf\Qwen3-8B-Q4_K_M.gguf"
# llama.cpp release b13414, Windows CUDA 12.4
LLAMA_SERVER_DIR = r"F:\models\llama.cpp"

MAX_RETRIES = 3

MAX_MODEL_LEN = 32768  # per prompt: input_token + output_token <= MAX_MODEL_LEN
MAX_OUTPUT_TOKENS = 8192
N_PARALLEL = 4  # prompts the server answers at the same time
# KV cache shared by all slots; 8 bit takes half the VRAM of 16 bit (~3.9 GB here for an 8B model)
KV_CACHE_TOKENS = 49152
KV_CACHE_TYPE = "q8_0"

SERVER_START_TIMEOUT_SECONDS = 5 * 60
REQUEST_TIMEOUT_SECONDS = 60 * 60

BATCH_SIZE = 1  # number of data rows injected into one prompt


# llama-server wrapper

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalLlamaServerPool:
    """One GGUF model in a local llama-server. generate_batch() sends up to
    N_PARALLEL prompts at once; the server batches them on the GPU."""

    def __init__(self, model_path: str, log: logging.Logger, name: str = "local"):
        self.name = name
        self.log = log
        self.max_model_len = MAX_MODEL_LEN
        self.max_output_tokens = MAX_OUTPUT_TOKENS
        self.session = requests.Session()

        port = _free_port()
        self.url = f"http://127.0.0.1:{port}"
        command = [
            str(Path(LLAMA_SERVER_DIR) / "llama-server.exe"),
            "--model", model_path,
            "--host", "127.0.0.1",  # only this machine can reach it
            "--port", str(port),
            "--n-gpu-layers", "999",  # the whole model on the GPU
            "--ctx-size", str(KV_CACHE_TOKENS),
            "--kv-unified",
            "--kv-unified-per-slot", str(MAX_MODEL_LEN),
            "--parallel", str(N_PARALLEL),
            "--flash-attn", "on",  # needed for a quantized KV cache
            "--cache-type-k", KV_CACHE_TYPE,
            "--cache-type-v", KV_CACHE_TYPE,
            "--jinja",
            "--reasoning-format", "none",  # keep <think>...</think> in the text, the parsers strip it
            "--no-webui",
            "--offline",
        ]
        self.log.info(
            f"Starting llama-server with '{model_path}' "
            f"(parallel={N_PARALLEL}, kv_cache={KV_CACHE_TOKENS} tokens {KV_CACHE_TYPE}, max_model_len={MAX_MODEL_LEN})"
        )
        self.server_log = open(get_run_log_dir("extraction") / "llama-server.txt", "a", encoding="utf-8")
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=self.server_log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self._wait_until_ready()
        except Exception:
            self.close()
            raise
        self.log.info(f"Model '{model_path}' loaded and ready at {self.url}")

    def _wait_until_ready(self) -> None:
        deadline = time.time() + SERVER_START_TIMEOUT_SECONDS
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(
                    f"llama-server exited with code {self.process.returncode}, see llama-server.txt in the log folder"
                )
            try:
                if self.session.get(f"{self.url}/health", timeout=5).status_code == 200:
                    return
            except requests.ConnectionError:
                pass
            time.sleep(2)
        raise TimeoutError(f"llama-server was not ready within {SERVER_START_TIMEOUT_SECONDS}s")

    def _post(self, path: str, payload: dict, timeout: float = 60) -> dict:
        response = self.session.post(f"{self.url}{path}", json=payload, timeout=timeout)
        if response.status_code != 200:
            raise RuntimeError(f"{path} returned {response.status_code}: {response.text[:500]}")
        return response.json()

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        return len(self._post("/tokenize", {"content": text, "add_special": False, "parse_special": True})["tokens"])

    def format_prompt(self, prompt: str, enable_thinking: bool = False) -> str:
        """The prompt wrapped in the model's chat template (taken from the GGUF file)."""
        return self._post(
            "/apply-template",
            {
                "messages": [{"role": "user", "content": prompt}],
                "chat_template_kwargs": {"enable_thinking": enable_thinking},
            },
        )["prompt"]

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
        follow it (guided decoding through a llama.cpp grammar).

        The chat template is applied first and the text goes to the raw /completion
        endpoint, like llm.generate() on Kaggle: through /v1/chat/completions the
        grammar would also apply to the <think></think> the template adds, and the
        server rejects the request."""
        payload = {
            "prompt": self.format_prompt(prompt, enable_thinking),
            "n_predict": self.max_output_tokens,
            "temperature": temperature,
            "top_p": 0.8,  # only the top 80% of probability mass is considered for the next token
            "top_k": 20,  # only the 20 most likely tokens are considered
            "min_p": 0.0,
            "repeat_penalty": 1.1,  # guards against small-model token-repeat loops
            "frequency_penalty": 0.3,  # penalizes tokens that already appeared in the output
            "cache_prompt": True,  # reuse the cached tokens of a prompt that starts the same way
        }
        if json_schema is not None:
            payload["json_schema"] = json_schema

        output = self._post("/completion", payload, timeout=REQUEST_TIMEOUT_SECONDS)
        text = (output.get("content") or "").strip()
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
        """Answer every prompt, N_PARALLEL at a time, in the order given. A prompt
        that fails returns "", the callers retry those."""
        if json_schemas is not None and len(json_schemas) != len(prompts):
            raise ValueError("json_schemas list must be of same length with prompt list")

        def one(i: int) -> str:
            schema = json_schemas[i] if json_schemas is not None else None
            try:
                return self.generate(prompts[i], temperature, schema, enable_thinking)
            except Exception as exc:
                self.log.warning(f"{self.name}: prompt {i + 1}/{len(prompts)} failed: {exc}")
                return ""

        with ThreadPoolExecutor(max_workers=N_PARALLEL) as executor:
            return list(executor.map(one, range(len(prompts))))

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.server_log.close()


def load_model(log: logging.Logger) -> LocalLlamaServerPool:
    if not MODEL_PATH:
        raise ValueError("MODEL_PATH is empty: set it to a .gguf file in extraction/run_extraction.py")
    if not Path(MODEL_PATH).is_file():
        raise FileNotFoundError(f"MODEL_PATH does not exist: {MODEL_PATH}")
    if not (Path(LLAMA_SERVER_DIR) / "llama-server.exe").is_file():
        raise FileNotFoundError(f"llama-server.exe not found in LLAMA_SERVER_DIR: {LLAMA_SERVER_DIR}")
    return LocalLlamaServerPool(MODEL_PATH, log)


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
        # also for the sites that send the salary themselves, which the extraction leaves alone
        check_salaries(pool, df, relevant_indices, log)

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
