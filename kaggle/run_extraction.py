"""
run_extraction.py — Phase B (Kaggle, GPU)
==========================================
Generic notebook logic (kept as a .py so it's reviewable/diffable; paste into a
Kaggle notebook cell, or use `jupytext` to sync it to a .ipynb 1:1).

Loops over every {platform}_{date}.parquet / .json pair in kaggle_to_process/,
runs relevance-check + extraction against a LOCAL model (no external API calls),
and writes raw (not yet taxonomy-resolved) results + logs.

Does NOT touch skills_taxonomy.json / industries_taxonomy.json — only reads
their confirmed_canonical_names to build the extraction prompt's enum list.
Taxonomy resolution happens later, locally, in Phase C.

Expected Kaggle input layout (from the uploaded dataset):
    /kaggle/input/<dataset-slug>/kaggle_to_process/{platform}_{date}.parquet
    /kaggle/input/<dataset-slug>/kaggle_to_process/{platform}_{date}.json
    /kaggle/input/<dataset-slug>/local_utils/shared/...   (copied shared/ + processors/)

Output layout (pulled back down by kaggle_execute_task afterward, landing at
/data_job_market_repo/kaggle_results/{result_data,logs}/ locally):
    /kaggle/working/result_data/{platform}_{date}.parquet
    /kaggle/working/logs/{platform}.log
"""

import json
import logging
import re
import sys
import time
from pathlib import Path

import pandas as pd

# local_utils is the copy of shared/ + processors/ uploaded alongside the data
sys.path.insert(0, "/kaggle/input/<dataset-slug>/local_utils")
from shared import transform_utils as tu
from shared.taxonomy import TaxonomyStore

INPUT_ROOT = Path("/kaggle/input/<dataset-slug>")
DATA_DIR = INPUT_ROOT / "kaggle_to_process"
TAXONOMY_DIR = INPUT_ROOT / "local_utils" / "shared"  # read-only snapshot

OUTPUT_ROOT = Path("/kaggle/working")
RESULT_DIR = OUTPUT_ROOT / "result_data"
LOG_DIR = OUTPUT_ROOT / "logs"
RESULT_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

MAX_RETRIES = 10
REQUEST_DELAY_SECONDS = 0.5  # local GPU inference, no rate limit — just a small breather


# ---------------------------------------------------------------------------
# Local model wrapper — qwen-lm/qwen-3/transformers/8b-awq/V1
# Adjust load args if you swap models later; everything downstream only
# depends on generate(prompt) -> str.
# ---------------------------------------------------------------------------

def load_model():
    from transformers import AutoModelForCausalLM, AutoTokenizer
    import torch

    model_path = "/kaggle/input/qwen-lm/qwen-3/transformers/8b-awq/1"  # Kaggle Models mount path
    tokenizer = AutoTokenizer.from_pretrained(model_path)
    model = AutoModelForCausalLM.from_pretrained(
        model_path, device_map="auto", torch_dtype=torch.float16,
    )
    return tokenizer, model


def generate(tokenizer, model, prompt: str, temperature: float = 0.1, max_new_tokens: int = 4096) -> str:
    """Single forward pass, JSON-only system instruction, returns raw text."""
    import torch

    messages = [
        {"role": "system", "content": "Respond with valid JSON only. No prose, no markdown fences."},
        {"role": "user", "content": prompt},
    ]
    inputs = tokenizer.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=True, return_tensors="pt"
    ).to(model.device)

    with torch.no_grad():
        output_ids = model.generate(
            inputs,
            max_new_tokens=max_new_tokens,
            temperature=max(temperature, 0.01),
            do_sample=temperature > 0,
        )
    new_tokens = output_ids[0][inputs.shape[-1]:]
    return tokenizer.decode(new_tokens, skip_special_tokens=True).strip()


# ---------------------------------------------------------------------------
# Per-file processing
# ---------------------------------------------------------------------------

def setup_kaggle_log(platform: str) -> logging.Logger:
    log = logging.getLogger(f"kaggle_{platform}")
    log.setLevel(logging.INFO)
    if not log.handlers:
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        file_handler = logging.FileHandler(LOG_DIR / f"{platform}.log", encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
    return log


def run_relevance_batches(tokenizer, model, df, todo_indices, meta, log):
    check_job_relevance = meta["check_job_relevance"]
    relevance_batch_size = meta["relevance_batch_size"]
    relevance_map, job_relevance_map = {}, {}

    for chunk_start in range(0, len(todo_indices), relevance_batch_size):
        chunk_idx = todo_indices[chunk_start: chunk_start + relevance_batch_size]
        profiles = tu.build_profiles(chunk_idx, df, meta["config"]["context"], meta["gemini_fields"], log)
        prompt = tu.build_relevance_prompt(profiles, check_job_relevance)

        flags = None
        for attempt in range(MAX_RETRIES):
            raw = generate(tokenizer, model, prompt, temperature=0.1)
            flags = tu.parse_relevance_response(raw, len(profiles), check_job_relevance)
            if flags is not None:
                break
            log.warning(f"Failed to parse relevance response, attempt {attempt + 1}/{MAX_RETRIES}.")
        if flags is None:
            log.error("Relevance check max retries exceeded, defaulting batch to not relevant.")
            flags = [{"is_data_relevant": False, "is_job_relevant": False} for _ in profiles]

        for profile, flag in zip(profiles, flags):
            idx = profile["idx"]
            job_relevance_map[idx] = flag["is_job_relevant"]
            relevance_map[idx] = flag["is_job_relevant"] and flag["is_data_relevant"]
        time.sleep(REQUEST_DELAY_SECONDS)

    return relevance_map, job_relevance_map


def run_extraction_batches(tokenizer, model, df_todo, relevant_indices, meta, log,
                            skills_names, industries_names):
    gemini_fields = meta["gemini_fields"]
    batch_size = meta["batch_size"]
    total_batches = (len(relevant_indices) + batch_size - 1) // batch_size
    log.info(f"Extraction: {len(relevant_indices)} rows | batch size={batch_size} | {total_batches} batches")

    for batch_num, chunk_start in enumerate(range(0, len(relevant_indices), batch_size), 1):
        chunk_idx = relevant_indices[chunk_start: chunk_start + batch_size]
        profiles = tu.build_profiles(chunk_idx, df_todo, meta["config"]["context"], gemini_fields, log)
        prompt = tu.build_extract_prompt(profiles, gemini_fields, skills_names, industries_names, log)

        results = None
        for attempt in range(MAX_RETRIES):
            raw = generate(tokenizer, model, prompt, temperature=0.1)
            results = tu.parse_extract_response(raw, len(profiles), gemini_fields)
            if results is not None:
                break
            log.warning(f"Failed to parse extraction response, attempt {attempt + 1}/{MAX_RETRIES}.")
        if results is None:
            log.error(f"Batch {batch_num}/{total_batches}: max retries exceeded, marking as error.")
            results = [{**{f: None for f in gemini_fields}, "error_log": "max retries exceeded"} for _ in profiles]

        for profile, result in zip(profiles, results):
            idx = profile["idx"]
            has_error = bool(result.get("error_log"))
            for field, value in result.items():
                if field not in df_todo.columns:
                    df_todo[field] = None
                if df_todo[field].dtype != object:
                    df_todo[field] = df_todo[field].astype(object)
                df_todo.at[idx, field] = value
            df_todo.at[idx, "is_data_relevant"] = True
            df_todo.at[idx, "is_processed"] = not has_error

        log.info(f"Batch {batch_num}/{total_batches} done.")
        time.sleep(REQUEST_DELAY_SECONDS)

    return df_todo


def process_file(tokenizer, model, parquet_path: Path, skills_store, industries_store):
    meta = json.loads(parquet_path.with_suffix(".json").read_text(encoding="utf-8"))
    platform = meta["platform"]
    log = setup_kaggle_log(platform)
    log.info(f"Starting extraction for {platform}, date {meta['target_date']}.")

    df = pd.read_parquet(parquet_path)
    df = tu.normalize_output_schema(df)

    skills_names = skills_store.confirmed_canonical_names
    industries_names = industries_store.confirmed_canonical_names

    # relevance check on every row (Kaggle output is always a fresh pass —
    # catch-up/merge logic lives locally in Phase C, not here)
    todo_indices = df.index.tolist()
    relevance_map, job_relevance_map = run_relevance_batches(tokenizer, model, df, todo_indices, meta, log)

    for idx in todo_indices:
        if meta["check_job_relevance"]:
            df.at[idx, "is_job_relevant"] = job_relevance_map.get(idx, True)
        if not relevance_map.get(idx, True):
            df.at[idx, "is_data_relevant"] = False
            df.at[idx, "is_processed"] = True  # skipped, not retried

    relevant_indices = [i for i in todo_indices if relevance_map.get(i, True)]
    skipped = len(todo_indices) - len(relevant_indices)
    log.info(f"Relevance done: {len(relevant_indices)} relevant, {skipped} skipped.")

    if relevant_indices:
        df_todo = df.loc[relevant_indices].copy()
        df_todo = run_extraction_batches(
            tokenizer, model, df_todo, relevant_indices, meta, log, skills_names, industries_names
        )
        df.update(df_todo)

    df = tu.normalize_output_schema(df)
    out_path = RESULT_DIR / f"{platform}_{meta['target_date']}.parquet"
    df.to_parquet(out_path, index=False)
    log.info(f"Saved raw results to {out_path}.")


def main():
    tokenizer, model = load_model()

    # read-only taxonomy snapshot — never written to from Kaggle
    skills_store = TaxonomyStore(path=str(TAXONOMY_DIR / "skills_taxonomy.json"))
    industries_store = TaxonomyStore(path=str(TAXONOMY_DIR / "industries_taxonomy.json"))

    parquet_files = sorted(DATA_DIR.glob("*.parquet"))
    logging.getLogger(__name__).info(f"Found {len(parquet_files)} files to process.")

    for parquet_path in parquet_files:
        process_file(tokenizer, model, parquet_path, skills_store, industries_store)


if __name__ == "__main__":
    main()
