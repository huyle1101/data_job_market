"""
careerviet_process.py — Phase A (local prep)
=============================================
Reads latest bronze CareerViet data, cleans/normalizes it, resolves which
fields the model needs to return, and exports a payload to kaggle_to_process/
for the Kaggle notebook to pick up. No model calls happen here.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date, city_mapping_array
from shared.log_utils import setup_process_log
from shared import transform_utils as tu

PLATFORM = "careerviet"

input_base_dir = Path("/data_job_market_repo/data/bronze/careerviet")
kaggle_to_process_dir = Path("/data_job_market_repo/kaggle_to_process")

UNTOUCH_COLS = ["posted_date_key", "due_date_key", "benefits", "job_url", "platform",
                "salary_currency", "salary_unit_text", "months_of_experience",
                "company_logo_url", "min_salary", "max_salary", "external_id",
                "is_salary_negotiable", "company_name"]
CONTEXT_COLS = ["job_description", "title"]
FILL_NULL_COLS = ["city_name"]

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
}


def run():
    import pandas as pd  # local import keeps module import light for Prefect scanning

    log = setup_process_log(PLATFORM)

    # setup dir
    target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
    log.info(f"Date found: {target_date}")
    input_dir = input_base_dir / f"date={target_date}"
    kaggle_to_process_dir.mkdir(parents=True, exist_ok=True)
    export_base = kaggle_to_process_dir / f"{PLATFORM}_{target_date}"

    # read data
    records = []
    for input_file in input_dir.glob("*.jsonl"):
        with open(input_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))

    if not records:
        log.warning(f"No records found for {target_date}, nothing to export.")
        return None

    job_location_raw = [r.get("jobLocation") for r in records]
    df = pd.json_normalize(records)

    # preprocess data
    existing_cols = {src: dst for src, dst in keep_rename.items() if src in df.columns}
    df = df.rename(columns=existing_cols)
    final_cols = [keep_rename[i] for i in keep_rename.keys() if i in existing_cols]
    df = df[final_cols]

    df["jobLocation"] = job_location_raw
    df["external_id"] = df["job_url"].str.extract(r"(\w+)\.html$")
    df["job_description"] = df["job_description"].apply(remove_html_tags)
    df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
    df["due_date_key"] = df["due_date_key"].apply(parse_date)

    extract_cities = lambda jl: [
        loc.get("address", {}).get("addressLocality")
        for loc in (jl if isinstance(jl, list) else [jl] if isinstance(jl, dict) else [])
        if isinstance(loc, dict) and loc.get("address", {}).get("addressLocality")
    ]
    df["city_name_original"] = df["jobLocation"].apply(extract_cities)
    df["city_name"] = city_mapping_array(
        df["city_name_original"].apply(lambda x: ", ".join(x) if isinstance(x, list) and x else None)
    )
    df["is_salary_negotiable"] = df["min_salary"].isna() & df["max_salary"].isna()
    df = df.drop(["city_name_original", "jobLocation"], axis=1)

    # config: untouch, context, fill_null
    config = {"untouch": UNTOUCH_COLS, "context": CONTEXT_COLS, "fill_null": FILL_NULL_COLS}

    # normalize schema + resolve which fields the model must return
    df = tu.normalize_output_schema(df)
    added = tu.add_missing_columns(df, tu.stg_cols)
    if added:
        log.info(f"Added missing staging columns with none: {added}")
    to_extract, fill_null_fields, llm_fields = tu.resolve_requested_fields(df, config, log)
    check_job_relevance = tu.is_facebook_style_platform(PLATFORM)

    log.info(f"Platform={PLATFORM} | check_job_relevance={check_job_relevance}")
    log.info(f"Fill_null fields needing model: {fill_null_fields}")
    log.info(f"To_extract columns: {to_extract}")
    log.info(f"Model will be asked to return: {llm_fields}")

    # export df to a file: parquet (data) + json (run metadata) sharing a base name
    df_export_path = export_base.with_suffix(".parquet")
    meta_export_path = export_base.with_suffix(".json")
    df.to_parquet(df_export_path, index=False)
    metadata = {
        "platform": PLATFORM,
        "target_date": target_date,
        "config": config,
        "llm_fields": llm_fields,
        "check_job_relevance": check_job_relevance,
        "batch_size": 5,
        "relevance_batch_size": 5,
    }
    meta_export_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    log.info(f"Exported {len(df)} rows to {df_export_path}")
    return df_export_path, meta_export_path


if __name__ == "__main__":
    run()
