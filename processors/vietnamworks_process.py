import json
import pandas as pd
from pathlib import Path
from datetime import date, timedelta
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import parse_date
from shared.log_utils import setup_process_log

log = setup_process_log("vietnamworks")

yesterday   = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
input_dir   = Path(f"f:/data_job_market_repo/data/bronze/vietnamworks/date={yesterday}")
output_dir  = Path(f"f:/data_job_market_repo/data/silver/vietnamworks")
output_file = output_dir / f"data_{yesterday}.parquet"
output_file.parent.mkdir(parents=True, exist_ok=True)

records = []
for input_file in input_dir.glob("*.jsonl"):
    with open(input_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

def extract_array_field(record, key, subkey):
    """Join values from a list-of-dicts into a comma-separated string."""
    items = record.get(key) or []
    return ", ".join(str(i[subkey]) for i in items if i.get(subkey))

rows = []
for r in records:
    rows.append({
        "job_id":           r.get("jobId"),
        "title":            r.get("jobTitle"),
        "job_description": (
             (r.get("jobDescription") or "") +
    ("\n" + r.get("jobRequirement") if r.get("jobRequirement") else "")).strip(),
        "job_url":          r.get("jobUrl"),
        "posted_date_key":  r.get("approvedOn"),
        "due_date_key":     r.get("expiredOn"),
        "employment_type":  r.get("typeWorkingId"),
        "min_salary":       r.get("salaryMin"),
        "max_salary":       r.get("salaryMax"),
        "salary_currency":  r.get("salaryCurrency"),
        "salary_unit_text": r.get("prettySalary"),
        "years_of_experience": r.get("yearsOfExperience"),
        # "min_age":          r.get("ageMin"),
        # "max_age":          r.get("ageMax"),
        "company_name":     r.get("companyName"),
        "company_logo_url": r.get("companyLogo"),
        "city_name":        extract_array_field(r, "workingLocations", "cityNameVI"),
        "industry":         extract_array_field(r, "industriesV3", "industryV3Name"),
        "skills":           extract_array_field(r, "skills", "skillName"),
        "benefits":         extract_array_field(r, "benefits", "benefitName"),
        "platform":         "VietnamWorks",
    })

df = pd.DataFrame(rows)

df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
df["due_date_key"]    = df["due_date_key"].apply(parse_date)

df.to_parquet(output_file, index=False)

log.info(f"{yesterday}: Flatten {len(df)} JSONL rows to {output_file}")