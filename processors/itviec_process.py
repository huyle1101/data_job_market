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

log = setup_process_log("itviec")

yesterday   = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
input_dir   = Path(f"f:/data_job_market_repo/data/bronze/itviec/date={yesterday}")
output_dir  = Path(f"f:/data_job_market_repo/data/silver/itviec")
output_file = output_dir / f"data_{yesterday}.parquet"
output_file.parent.mkdir(parents=True, exist_ok=True)


records = []
for input_file in input_dir.glob("*.jsonl"):
    with open(input_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

def extract_city(r):
    loc = r.get("jobLocation")
    if isinstance(loc, list) and loc:
        return loc[0].get("address", {}).get("addressRegion")
    elif isinstance(loc, dict):
        return loc.get("address", {}).get("addressRegion")
    return None

df = pd.json_normalize(records)

df["jobLocation.address.addressRegion"] = [extract_city(r) for r in records]

keep_rename = {
    "title":                                     "title",
    "industry":                                  "industry",
    "job_domain":                                "job_domain",
    "description":                               "job_description",
    "datePosted":                                "posted_date_key",
    "validThrough":                              "due_date_key",
    "employmentType":                            "employment_type",
    "skills":                                    "skills",
    "jobBenefits":                               "benefits",
    "job_url":                                   "job_url",
    "platform":                                  "platform",
    "baseSalary.currency":                       "salary_currency",
    "baseSalary.value.unitText":                 "salary_unit_text",
    "baseSalary.value.minValue":                 "min_salary",
    "baseSalary.value.maxValue":                 "max_salary",
    "experienceRequirements.monthsOfExperience": "months_of_experience",
    "hiringOrganization.name":                   "company_name",
    "hiringOrganization.logo":                   "company_logo_url",
    "jobLocation.address.addressRegion":         "city_name",
}

existing_cols = {src: dst for src, dst in keep_rename.items() if src in df.columns}
df = df.rename(columns=existing_cols)
df = df[list(existing_cols.values())]

# extract job_id as the last 4 digits of the url
df["job_id"] = df["job_url"].str.extract(r"(\d{4,})$")


def merge_domain_into_industry(row):
    industry = row["industry"] or ""
    domains  = row.get("job_domain") or []
    if isinstance(domains, list):
        domains = [d.strip() for d in domains if d.strip()]
    cleaned  = ", ".join(domains)
    if industry and cleaned:
        return f"{industry}, {cleaned}"
    return industry or cleaned

df["industry"] = df.apply(merge_domain_into_industry, axis=1)
df = df.drop(columns=["job_domain"])

df["job_description"] = df["job_description"].apply(remove_html_tags)
df["benefits"]        = df["benefits"].apply(remove_html_tags)
df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
df["due_date_key"]    = df["due_date_key"].apply(parse_date)

df.to_parquet(output_file, index=False)

log.info(f"{yesterday}: Flatten {len(df)} JSONL rows to {output_file}")