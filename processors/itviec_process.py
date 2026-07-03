import json
import re
import pandas as pd
from pathlib import Path
from datetime import date, timedelta
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date, city_mapping
from shared.log_utils import setup_process_log
from shared.api_utils import LLMJobExtractor
from dotenv import load_dotenv


def run():
    load_dotenv()

    log = setup_process_log("itviec")

    input_base_dir = Path("/data_job_market_repo/data/bronze/itviec")
    target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
    log.info(f"Date found: {target_date}")
    input_dir = input_base_dir / f"date={target_date}"
    output_dir = Path("/data_job_market_repo/data/silver/itviec")
    output_file = output_dir / f"data_{target_date}.parquet"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    records = []
    for input_file in input_dir.glob("*.jsonl"):
        with open(input_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))

    df = pd.json_normalize(records)

    # extract city_name from nested list/dict after flattening
    df['city_name'] = df['jobLocation'].apply(
        lambda x: x[0].get('address', {}).get('addressRegion') 
        if isinstance(x, list) and len(x) > 0 and isinstance(x[0], dict) 
        else None
    )

    df['city_name'] = city_mapping(df['city_name'])

    keep_rename = {
        "title":                                     "title",
        "description":                               "job_description",
        "datePosted":                                "posted_date_key",
        "validThrough":                              "due_date_key",
        "jobBenefits":                               "benefits",
        "job_url":                                   "job_url",
        "baseSalary.currency":                       "salary_currency",
        "baseSalary.value.unitText":                 "salary_unit_text",
        "baseSalary.value.minValue":                 "min_salary",
        "baseSalary.value.maxValue":                 "max_salary",
        "experienceRequirements.monthsOfExperience": "months_of_experience",
        "hiringOrganization.name":                   "company_name",
        "hiringOrganization.logo":                   "company_logo_url",
        "platform": "platform",
        "city_name": "city_name"
    }

    existing_cols = {src: dst for src, dst in keep_rename.items() if src in df.columns}
    df = df.rename(columns=existing_cols)
    df = df[list(existing_cols.values())]

    df["job_description"] = df["job_description"].apply(remove_html_tags)
    df["benefits"]        = df["benefits"].apply(remove_html_tags)
    df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
    df["due_date_key"]    = df["due_date_key"].apply(parse_date)

    df['is_salary_negotiable'] = df['min_salary'].isna() & df['max_salary'].isna()

    # extract job_id as the last 4 digits of the url
    df["external_id"] = df["job_url"].str.extract(r"(\d{4,})$")

    UNTOUCH_COLS = ["posted_date_key","due_date_key","benefits","job_url","platform","salary_currency","salary_unit_text","months_of_experience","company_logo_url", "min_salary","max_salary", "external_id", "is_salary_negotiable","company_name", "company_external_id"]

    extractor = LLMJobExtractor(
        df=df,
        output_parquet=str(output_file),
        config={
            'untouch': UNTOUCH_COLS,
            'context': ['job_description', 'title'],
            'fill_null': ['city_name']
        },
        gemini_key_list=[os.getenv(f"GEMINI_KEY_{i:02d}") for i in range(1, 7)],
        groq_key_list=[os.getenv(f"GROQ_KEY_{i:02d}") for i in range(1, 8)],
        cerebras_key_list=[os.getenv(f"CEREBRAS_KEY_{i:02d}") for i in range(1, 3)],
        openrouter_key_list=[os.getenv(f"OR_KEY_{i:02d}") for i in range(1, 7)]
    )
    df_final, status = extractor.run()

    log.info(f"{target_date}: Extracted {len(df_final)} rows -> {output_file}")
    log.info(status)


if __name__ == "__main__":
    run()
