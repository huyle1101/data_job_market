import json
import re
import pandas as pd
from pathlib import Path
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date, city_mapping
from shared.log_utils import setup_process_log
from shared import transform_utils as tu

PLATFORM = "topcv"
input_base_dir = Path(f"/data_job_market_repo/data/bronze/{PLATFORM}")
kaggle_to_process_dir = Path("/data_job_market_repo/kaggle_to_process")
UNTOUCH_COLS = ["posted_date_key","due_date_key","benefits","job_url","platform","salary_currency","salary_unit_text","months_of_experience","company_logo_url", "min_salary","max_salary", "external_id", "is_salary_negotiable","company_name", "company_external_id"]
CONTEXT_COLS = ['job_description', 'title']
FILL_NULL_COLS = ['city_name']


def run():
    log = setup_process_log(PLATFORM) 

    target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
    log.info(f"Date found: {target_date}")
    input_dir = input_base_dir / f"date={target_date}"
    kaggle_to_process_dir.mkdir(parents=True, exist_ok=True)
    export_base = kaggle_to_process_dir / f"{PLATFORM}_{target_date}"

    records = []
    for input_file in input_dir.glob("*.jsonl"):
        with open(input_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))

    df = pd.json_normalize(records)

    keep_rename = {
        "title":                                     "title",
        "description":                               "job_description",
        "datePosted":                                "posted_date_key",
        "validThrough":                              "due_date_key",
        "industry":                                  "industries",
        "jobBenefits":                               "benefits",
        "job_url":                                   "job_url",
        "employmentType":                            "employment_type",
        "general_information":                       "other_information",
        "platform":                                  "platform",
        "baseSalary.currency":                       "salary_currency",
        "baseSalary.value.unitText":                 "salary_unit_text",
        "baseSalary.value.minValue":                 "min_salary",
        "baseSalary.value.maxValue":                 "max_salary",
        "experienceRequirements.monthsOfExperience": "months_of_experience",
        "hiringOrganization.logo":                   "company_logo_url",
        "hiringOrganization.name":                   "company_name",
        "identifier.value":                          "company_external_id",
        "jobLocation.address.addressRegion":         "city_name",
    }

    existing_cols   = {src: dst for src, dst in keep_rename.items() if src in df.columns}
    df = df.rename(columns=existing_cols)
    final_cols = [keep_rename[i] for i in keep_rename.keys()]
    df = df[final_cols]

    # extract job id as characters before .html
    df["external_id"] = df["job_url"].str.extract(r"(\w+)\.html$")

    df["job_description"] = df["job_description"].apply(remove_html_tags)
    df["benefits"]        = df["benefits"].apply(remove_html_tags)
    df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
    df["due_date_key"]    = df["due_date_key"].apply(parse_date)
    df['is_salary_negotiable'] = df['min_salary'].isna() & df['max_salary'].isna()
    df['city_name'] = city_mapping(df['city_name'])


    for i in range(len(df)):
        df.loc[i, 'employment_type'] = None
        df.loc[i, 'industries'] = None
        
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
