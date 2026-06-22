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
from shared.api_utils import GeminiJobExtractor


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


keep_rename = {
    "title":                                     "title",
    "description":                               "job_description",
    "datePosted":                                "posted_date",
    "validThrough":                              "due_date",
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
df["posted_date"] = df["posted_date"].apply(parse_date)
df["due_date"]    = df["due_date"].apply(parse_date)
df['is_salary_negotiable'] = df['min_salary'].isna() & df['max_salary'].isna()
df['employment_type'] = df['employment_type'].str.replace('_', ' ').str.title()
df['city_name'] = city_mapping(df['city_name'])

REMAIN_COLS     = ["title","job_description","posted_date","due_date","benefits","job_url","other_information","platform","salary_currency","salary_unit_text","months_of_experience","company_logo_url", "min_salary","max_salary", "external_id", "is_salary_negotiable","company_name", "company_external_id", "city_name"]
EXTRACT_COLS    = ["job_description","platform","industries","employment_type"]

# "industries" here is the raw source field (TopCV "industry") — wipe it before
# extraction so Gemini fills it from scratch instead of seeing (and being
# biased by) the topcv-side value. Note: _has_value([]) is False, so an empty
# list here is also simply omitted from the row text shown to Gemini anyway.
df["industries"] = [[] for _ in range(len(df))]


extractor = GeminiJobExtractor.from_env(platform="topcv")
df_final, status = extractor.run(
    df=df,
    output_parquet=str(output_file),
    remain_cols=REMAIN_COLS,
    extract_cols=EXTRACT_COLS,
)
log.info(f"{yesterday}: Extracted {len(df_final)} rows -> {output_file}")
log.info(status)