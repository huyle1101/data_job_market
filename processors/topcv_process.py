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
from shared.api_utils import GeminiJobExtractor, load_keys_and_models_from_env


log = setup_process_log("topcv") 


target_date = "2026-06-08"
yesterday = locals().get("target_date") or (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
# yesterday   = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
input_dir   = Path(f"f:/data_job_market_repo/data/bronze/topcv/date={yesterday}")
output_dir  = Path(f"f:/data_job_market_repo/data/silver/topcv")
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

# identifier.name and hiringOrganization.name both map to company_name
# coalesce: prefer hiringOrganization.name, fall back to identifier.name
if "hiringOrganization.name" in df.columns and "identifier.name" in df.columns:
    df["company_name"] = df["hiringOrganization.name"].fillna(df["identifier.name"])
elif "hiringOrganization.name" in df.columns:
    df["company_name"] = df["hiringOrganization.name"]
elif "identifier.name" in df.columns:
    df["company_name"] = df["identifier.name"]

keep_rename = {
    "title":                                     "title",
    "description":                               "job_description",
    "datePosted":                                "posted_date_key",
    "validThrough":                              "due_date_key",
    "industry":                                  "industry",
    "jobBenefits":                               "benefits",
    "job_url":                                   "job_url",
    "employmentType":                            "employment_type",
    "skills":                                    "skills",
    "general_information":                       "other_information",
    "platform":                                  "platform",
    "baseSalary.currency":                       "salary_currency",
    "baseSalary.value.unitText":                 "salary_unit_text",
    "baseSalary.value.minValue":                 "min_salary",
    "baseSalary.value.maxValue":                 "max_salary",
    "experienceRequirements.monthsOfExperience": "months_of_experience",
    "hiringOrganization.logo":                   "company_logo_url",
    "jobLocation.address.addressRegion":         "city_name",
}

# company_name was already coalesced above — add it to the final column list
existing_cols   = {src: dst for src, dst in keep_rename.items() if src in df.columns}
df = df.rename(columns=existing_cols)

final_cols = list(existing_cols.values()) + (["company_name"] if "company_name" in df.columns else [])
# deduplicate while preserving order
seen = set()
final_cols = [c for c in final_cols if not (c in seen or seen.add(c))]

df = df[final_cols]

# extract job id as characters before .html
df["job_id"] = df["job_url"].str.extract(r"(\w+)\.html$")

df["job_description"] = df["job_description"].apply(remove_html_tags)
df["benefits"]        = df["benefits"].apply(remove_html_tags)
df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
df["due_date_key"]    = df["due_date_key"].apply(parse_date)

# df.to_parquet(output_file, index=False)

# log.info(f"{yesterday}: Flatten {len(df)} JSONL rows to {output_file}")

extractor = GeminiJobExtractor.from_env(platform="topcv")
df_extracted, status = extractor.run(df=df, output_parquet=str(output_file))
log.info(f"{yesterday}: Extracted {len(df_extracted)} rows → {output_file}")
print(status)