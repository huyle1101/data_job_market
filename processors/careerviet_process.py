import pandas as pd
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date, city_mapping_array
from shared.log_utils import setup_process_log
from shared.config import PROCESS_RECENT_DAYS
from shared import transform_utils as tu
from datetime import datetime

PLATFORM = "careerviet"
log = setup_process_log(PLATFORM)
input_base_dir = Path("f:/data_job_market_repo/data/bronze/careerviet")
extraction_to_process_dir = Path("f:/data_job_market_repo/extraction_to_process")

UNTOUCH_COLS = ["posted_date_key", "due_date_key", "benefits", "job_url", "platform",
                "salary_currency", "salary_unit_text", "months_of_experience",
                "company_logo_url", "min_salary", "max_salary", "external_id",
                "company_name", 'scraped_at']
CONTEXT_COLS = ["job_description", "title"]
FILL_NULL_COLS = ["city_name"]

STATE_FILENAME = "_processed_files.json"
def _load_processed_files(date_input_dir: Path) -> set:
    '''Load processed jsonl file from the state file, return a set of processed file names'''
    state_path = date_input_dir / STATE_FILENAME
    if not state_path.exists():
        return set()
    text = state_path.read_text(encoding="utf-8").strip()
    # an interrupted write used to leave an empty file (2026-10-26): nothing recorded yet
    return set(json.loads(text).get("processed_files", [])) if text else set()

def _save_processed_files(date_input_dir: Path, processed: set):
    state_path = date_input_dir / STATE_FILENAME
    tmp_path = state_path.with_name(state_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps({"processed_files": sorted(processed)}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(tmp_path, state_path)  # all or nothing: never a half-written file


def setup_dirs(recursive=False):
    global target_date, input_dir, export_base
    extraction_to_process_dir.mkdir(parents=True, exist_ok=True)

    if recursive:
        target_date = sorted(d.name.split("=")[1] for d in input_base_dir.glob("date=*"))
        log.info(f"Date found: {' '.join(target_date)}")
        input_dir = [input_base_dir / f"date={d}" for d in target_date]
        export_base = [extraction_to_process_dir / f"{PLATFORM}_{d}" for d in target_date]
    else:
        # the newest date folders only: a day whose run failed is caught up by the next run
        target_date = sorted(d.name.split("=")[1] for d in input_base_dir.glob("date=*"))[-PROCESS_RECENT_DAYS:]
        log.info(f"Date found: {' '.join(target_date)}")
        input_dir = [input_base_dir / f"date={d}" for d in target_date]
        export_base = [extraction_to_process_dir / f"{PLATFORM}_{d}" for d in target_date]


def _pick_city(address: dict):
    """Return the address field that holds the province/city.
    CareerViet kept it in addressLocality until 2026-12-10 and moved it to
    addressRegion on 2026-12-11; the other field holds the district."""
    for key in ("addressRegion", "addressLocality"):
        name = address.get(key)
        if name and city_mapping_array(pd.Series([name])).iloc[0]:
            return name
    return address.get("addressLocality") or address.get("addressRegion")


def _process_one_date(log, date_str, date_input_dir, date_export_base):
    """Read/clean/normalize/export a single date's data. Returns (df_path, meta_path) or None."""
    # read data
    records = []
    already_processed = _load_processed_files(date_input_dir)
    new_files = [f for f in date_input_dir.glob("*.jsonl") if f.name not in already_processed]

    if not new_files:
        log.info(f"[{date_str}] No new files to process, skipping")
        return None

    for input_file in new_files:
        with open(input_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))

    if not records:
        log.warning(f"No records found for {date_str}, nothing to export.")
        return None

    job_location_raw = [r.get("jobLocation") for r in records]
    df = pd.json_normalize(records)

    # preprocess data
    
    keep_rename = {
        "title": "title",
        "description": "job_description",
        "datePosted": "posted_date_key",
        "validThrough": "due_date_key",
        "jobBenefits": "benefits",
        "url": "job_url",
        "platform": "platform",
        "baseSalary.currency": "salary_currency",
        "baseSalary.value.unitText": "salary_unit_text",
        "baseSalary.value.minValue": "min_salary",
        "baseSalary.value.maxValue": "max_salary",
        "experienceRequirements.monthsOfExperience": "months_of_experience",
        "educationRequirements.alternateName": "education_level",
        "hiringOrganization.name": "company_name",
        "hiringOrganization.logo": "company_logo_url",
        "jobLocation": "jobLocation",
        'scraped_at': 'scraped_at',
    }

    existing_cols = {src: dst for src, dst in keep_rename.items() if src in df.columns}
    df = df.rename(columns=existing_cols)
    final_cols = [keep_rename[i] for i in keep_rename.keys() if i in existing_cols]
    df = df[final_cols]
    
    df["jobLocation"] = job_location_raw
    extract_cities = lambda jl: [
        _pick_city(loc["address"])
        for loc in (jl if isinstance(jl, list) else [jl] if isinstance(jl, dict) else [])
        if isinstance(loc, dict) and isinstance(loc.get("address"), dict) and _pick_city(loc["address"])
    ]
    df["city_name_original"] = df["jobLocation"].apply(extract_cities)
    df["city_name"] = city_mapping_array(
        df["city_name_original"].apply(lambda x: ", ".join(x) if isinstance(x, list) and x else None)
    )
    
    df.drop_duplicates(subset=['job_url'], keep='first', inplace=True)
    
    # normalize schema + resolve which fields the model must return
    config = {"untouch": UNTOUCH_COLS, "context": CONTEXT_COLS, "fill_null": FILL_NULL_COLS}
    df = tu.normalize_output_schema(df)
    added = tu.add_missing_columns(df, tu.stg_cols)
    if added:
        log.info(f"[{date_str}] Added missing staging columns with none: {added}")
    to_extract, fill_null_fields, llm_fields = tu.resolve_requested_fields(df, config, log)
    check_job_relevance = tu.platform_is_facebook(PLATFORM)

    log.info(f"[{date_str}] Platform={PLATFORM} | check_job_relevance={check_job_relevance}")
    log.info(f"[{date_str}] Fill_null fields needing model: {fill_null_fields}")
    log.info(f"[{date_str}] To_extract columns: {to_extract}")
    log.info(f"[{date_str}] Model will be asked to return: {llm_fields}")
    

    # preprocess
    df["external_id"] = df["job_url"].str.extract(r"(\w+)\.html$")
    df["job_description"] = df["job_description"].apply(remove_html_tags)
    df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
    df["due_date_key"] = df["due_date_key"].apply(parse_date)

    # df["is_salary_negotiable"] = df["min_salary"].isna() & df["max_salary"].isna()
    df = df.drop(["city_name_original", "jobLocation"], axis=1)


    # export df to a file: parquet (data) + json (run metadata) sharing a base name
    run_ts = datetime.now().strftime("%H%M%S")
    df_export_path = date_export_base.parent / f"{date_export_base.name}_{run_ts}.parquet"
    meta_export_path = date_export_base.parent / f"{date_export_base.name}_{run_ts}.json" 
    df.to_parquet(df_export_path, index=False)
    metadata = {
        "platform": PLATFORM,
        "target_date": date_str,
        "config": config,
        "llm_fields": llm_fields,
        "check_job_relevance": check_job_relevance,
    }
    meta_export_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    
    _save_processed_files(date_input_dir, already_processed | {f.name for f in new_files})

    log.info(f"[{date_str}] Exported {len(df)} rows to {df_export_path}")
    return df_export_path, meta_export_path


def run(recursive=False):
    """recursive=False: the PROCESS_RECENT_DAYS newest date folders. recursive=True: every date folder.
    Either way, files already listed in a folder's _processed_files.json are skipped."""
    setup_dirs(recursive=recursive)
    results = {}
    for date_str, date_input_dir, date_export_base in zip(target_date, input_dir, export_base):
        results[date_str] = _process_one_date(log, date_str, date_input_dir, date_export_base)
    return results


if __name__ == "__main__":
    run(recursive="--all-days" in sys.argv)
