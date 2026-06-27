import pandas as pd
import os
from pathlib import Path
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.log_utils import setup_process_log

log = setup_process_log("uni_process")

def read_input(platform: str) -> pd.DataFrame:
    input_dir = Path(f"f:/data_job_market_repo/data/silver/{platform}")

    parquet_files = list(input_dir.glob("data_*.parquet"))
    if not parquet_files:
        log.warning(f"[{platform}] No parquet files found in {input_dir}")
        return pd.DataFrame()

    target_date = max(f.stem.split("_")[1] for f in parquet_files)
    target_file = input_dir / f"data_{target_date}.parquet"
    log.info(f"[{platform}] Date found: {target_date}")

    df = pd.read_parquet(target_file)
    log.info(f"[{platform}] Read {len(df)} rows from {target_file.name}")

    return df

platforms = ["careerviet", "facebook", "itviec", "linkedin", "topcv", "vietnamworks"]

for platform in platforms:
    df = read_input(platform)
    if df.empty:
        continue
    globals()[platform] = df # turn platform string into a global var 

careerviet =  globals().get("careerviet", pd.DataFrame())
facebook = globals().get("facebook", pd.DataFrame())
itviec = globals().get("itviec", pd.DataFrame())
linkedin = globals().get("linkedin", pd.DataFrame())
topcv = globals().get("topcv", pd.DataFrame())
vietnamworks = globals().get("vietnamworks", pd.DataFrame())

STG_COLS = [
    'platform', 'keyword', 'external_id', 'job_url',

    'title', 'job_description', 'benefits',
    'employment_type', 'seniority_level', 'education_level', 'work_type',

    'posted_date_key', 'due_date_key',

    'min_salary', 'max_salary', 'is_salary_negotiable',
    'salary_currency', 'salary_unit_text',

    'min_experience', 'max_experience', 'months_of_experience',

    'city_name',

    'company_name', 'company_logo_url',

    'industries', 'industry_category',
    'skills', 'skill_category', 'proficiency_level',

    'extracted_at',
]

careerviet = None