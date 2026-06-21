import json
import re
import pandas as pd
from pathlib import Path
from datetime import date, timedelta
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import remove_html_tags, parse_date, normalize_list_col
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

df["company_name"] = df["hiringOrganization.name"]

keep_rename = {
    "title":                                     "title",
    "description":                               "job_description",
    "datePosted":                                "posted_date",
    "validThrough":                              "due_date",
    "industry":                                  "industries",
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

existing_cols   = {src: dst for src, dst in keep_rename.items() if src in df.columns}
df = df.rename(columns=existing_cols)
final_cols = [keep_rename[i] for i in keep_rename.keys()]
df = df[final_cols]

# extract job id as characters before .html
df["job_id"] = df["job_url"].str.extract(r"(\w+)\.html$")

df["job_description"] = df["job_description"].apply(remove_html_tags)
df["benefits"]        = df["benefits"].apply(remove_html_tags)
df["posted_date"] = df["posted_date"].apply(parse_date)
df["due_date"]    = df["due_date"].apply(parse_date)


FINAL_COL_ORDER = ["title","job_description","posted_date","due_date","industries","benefits","job_url","employment_type","skills","other_information","platform","salary_currency","salary_unit_text","min_salary","max_salary","months_of_experience","company_logo_url","city_name"]
REMAIN_COLS     = ["title","job_description","posted_date","due_date","benefits","job_url","other_information","platform","salary_currency","salary_unit_text","months_of_experience","company_logo_url"]
EXTRACT_COLS    = ["job_description","platform","industries","employment_type","skills","min_salary","max_salary","city_name"]

df_remain     = df[REMAIN_COLS].copy()
df_to_extract = df[EXTRACT_COLS].copy()
df_to_extract["skills"] = [[] for _ in range(len(df_to_extract))]

# df.to_parquet(output_file, index=False)

# log.info(f"{yesterday}: Flatten {len(df)} JSONL rows to {output_file}")

extractor = GeminiJobExtractor.from_env(platform="topcv")
df_extracted, status = extractor.run(df=df_to_extract, output_parquet=str(output_file))
log.info(f"{yesterday}: Extracted {len(df_extracted)} rows → {output_file}")

df_final = df_remain.join(
    df_extracted.drop(columns=["job_description","platform"]),
    how="left"
)[FINAL_COL_ORDER]
df_final["industries"] = df_final["industries"].apply(normalize_list_col)
df_final["industries"].apply(type).value_counts()

df_final.to_parquet(output_file)
print(status)