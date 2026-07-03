import json
import pandas as pd
from pathlib import Path
import os
import sys
import re
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import parse_date, city_mapping_array
from shared.log_utils import setup_process_log
from shared.api_utils import LLMJobExtractor


def run():
    log = setup_process_log("vietnamworks")

    input_base_dir = Path("/data_job_market_repo/data/bronze/vietnamworks")
    target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
    log.info(f"Date found: {target_date}")
    input_dir = input_base_dir / f"date={target_date}"
    output_dir = Path("/data_job_market_repo/data/silver/vietnamworks")
    output_file = output_dir / f"data_{target_date}.parquet"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    def detect_salary_unit(text):
        if text is None or pd.isna(text):
            return None
        
        text_lower = str(text).lower()
        
        if re.search(r"thương\s*lượng", text_lower):
            return None
        
        if re.search(r"\btháng\b", text_lower):
            return "MONTH"
        elif re.search(r"\bquý\b", text_lower):
            return "QUARTER"
        elif re.search(r"\bnăm\b", text_lower):
            return "YEAR"
        
        return None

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
            "external_id":           r.get("jobId"),
            "title":            r.get("jobTitle"),
            "job_description": (
                 (r.get("jobDescription") or "") +
        ("\n" + r.get("jobRequirement") if r.get("jobRequirement") else "")).strip(), # merge job requirements into job description
            "job_url":          r.get("jobUrl"),
            "posted_date_key":  r.get("approvedOn"),
            "due_date_key":     r.get("expiredOn"),
            "min_salary":       r.get("salaryMin"),
            "max_salary":       r.get("salaryMax"),
            "salary_currency":  r.get("salaryCurrency"),
            "pretty_salary": r.get("prettySalary"),
            "company_name":     r.get("companyName"),
            "company_logo_url": r.get("companyLogo"),
            "company_external_id": r.get("companyId"),
            "city_list":        extract_array_field(r, "workingLocations", "cityNameVI"),
            "benefits":         extract_array_field(r, "benefits", "benefitName"),
            "platform":         "VietnamWorks",
            "months_of_experience": r.get("yearsOfExperience") // 12
        })

    df = pd.DataFrame(rows)

    df["posted_date_key"] = df["posted_date_key"].apply(parse_date)
    df["due_date_key"]    = df["due_date_key"].apply(parse_date)
    df['salary_unit_text'] = df["pretty_salary"].apply(detect_salary_unit)
    df['city_name'] = city_mapping_array(df["city_list"])
    df['is_salary_negotiable'] = df['min_salary'].isna() & df['max_salary'].isna()

    UNTOUCH_COLS     = ["posted_date_key","due_date_key","benefits","job_url","platform","salary_currency","salary_unit_text","months_of_experience","company_logo_url", "min_salary","max_salary", "external_id", "is_salary_negotiable","company_name", "company_external_id"]

    extractor = LLMJobExtractor(
        df=df,
        output_parquet=str(output_file),
        config={
            'untouch': UNTOUCH_COLS,
            'context': ['job_description', 'title'],
            'fill_null': ['city_name']
        },
        gemini_key_list=[os.getenv(f"GEMINI_KEY_{i:02d}") for i in range(7, 13)],
        groq_key_list=[os.getenv(f"GROQ_KEY_{i:02d}") for i in range(8, 15)],
        cerebras_key_list=[os.getenv(f"CEREBRAS_KEY_{i:02d}") for i in range(3, 5)],
        openrouter_key_list=[os.getenv(f"OR_KEY_{i:02d}") for i in range(7, 13)]
    )
    df_final, status = extractor.run()

    log.info(f"{target_date}: Extracted {len(df_final)} rows -> {output_file}")
    log.info(status)


if __name__ == "__main__":
    run()
