import json
import re
import pandas as pd
from pathlib import Path
from datetime import date, timedelta
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date, city_mapping_array
from shared.api_utils import GeminiJobExtractor
from shared.log_utils import setup_process_log

log = setup_process_log("careerviet")

input_base_dir = Path("/data_job_market_repo/data/bronze/careerviet")
target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
log.info(f"Date found: {target_date}")
input_dir = input_base_dir / f"date={target_date}"
output_dir = Path("/data_job_market_repo/data/silver/careerviet")
output_file = output_dir / f"data_{target_date}.parquet"
output_file.parent.mkdir(parents=True, exist_ok=True)

records = []
for input_file in input_dir.glob("*.jsonl"):
    with open(input_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

job_location_raw = [r.get("jobLocation") for r in records]

df = pd.json_normalize(records)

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

existing_cols = {src: dst for src, dst in keep_rename.items() if src in df.columns}
df = df.rename(columns=existing_cols)
final_cols = [keep_rename[i] for i in keep_rename.keys() if i in existing_cols]
df = df[final_cols]


df["jobLocation"] = job_location_raw

# extract job_id as characters before .html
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

df = df.drop(['city_name_original', 'jobLocation'], axis=1)

UNTOUCH_COLS = ["posted_date_key", "due_date_key", "benefits", "job_url", "platform",
                "salary_currency", "salary_unit_text", "months_of_experience",
                "company_logo_url", "min_salary", "max_salary", "external_id",
                "is_salary_negotiable", "company_name"]

extractor = GeminiJobExtractor(
    df=df,
    output_parquet=str(output_file),
    config={
        "untouch": UNTOUCH_COLS,
        "context": ["job_description", "title"],
        "fill_null": ["city_name"],
    },
    api_key_list=[os.getenv(f"API_KEY_{i:02d}") for i in range(13, 19)],
    model_list=[os.getenv(f"MODEL_{i:02d}") for i in range(1, 5)],
)
df_final, status = extractor.run()

log.info(f"{target_date}: Extracted {len(df_final)} rows -> {output_file}")
log.info(status)


