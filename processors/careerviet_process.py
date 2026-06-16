import json
import re
import pandas as pd
from pathlib import Path
from datetime import date, timedelta
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date
from shared.log_utils import setup_process_log

log = setup_process_log("careerviet")

yesterday   = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
input_dir   = Path(f"f:/data_job_market_repo/data/bronze/careerviet/date={yesterday}")
output_dir  = Path(f"f:/data_job_market_repo/data/silver/careerviet")
output_file = output_dir / f"data_{yesterday}.parquet"
output_file.parent.mkdir(parents=True, exist_ok=True)

records = []
for input_file in input_dir.glob("*.jsonl"):
    with open(input_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

df = pd.json_normalize(records)

keep_cols = [
    "title",
    "description",
    "datePosted",
    "validThrough",
    "industry",
    "jobBenefits",
    "url",
    "employmentType",
    "skills",
    "other_information",
    "platform",
    "baseSalary.currency",
    "baseSalary.value.unitText",
    "baseSalary.value.minValue",
    "baseSalary.value.maxValue",
    "experienceRequirements.monthsOfExperience",
    "educationRequirements.alternateName",
    "hiringOrganization.name",
    "hiringOrganization.logo",
    "jobLocation.address.addressLocality",
]

df = df[[col for col in keep_cols if col in df.columns]]

df = df.rename(columns={
    "description":                               "job_description",
    "datePosted":                                "posted_date_key",
    "validThrough":                              "due_date_key",
    "jobBenefits":                               "benefits",
    "url":                                       "job_url",
    "employmentType":                            "employment_type",
    "baseSalary.currency":                       "salary_currency",
    "baseSalary.value.unitText":                 "salary_unit_text",
    "baseSalary.value.minValue":                 "min_salary",
    "baseSalary.value.maxValue":                 "max_salary",
    "experienceRequirements.monthsOfExperience": "months_of_experience",
    "educationRequirements.alternateName":       "education_level",
    "hiringOrganization.name":                   "company_name",
    "hiringOrganization.logo":                   "company_logo_url",
    "jobLocation.address.addressLocality":       "city_name",
})

# extract job_id as characters before .html
df["job_id"] = df["job_url"].str.extract(r"(\w+)\.html$")

df["job_description"] = df["job_description"].apply(remove_html_tags)
df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
df["due_date_key"]    = df["due_date_key"].apply(parse_date)

df.to_parquet(output_file, index=False)

log.info(f"{yesterday}: Flatten {len(df)} JSONL rows to {output_file}")