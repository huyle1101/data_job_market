import pandas as pd
pd.set_option('display.max_colwidth', None)
pd.set_option('display.max_columns', None)
import os
from pathlib import Path
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.log_utils import setup_process_log
from shared.processor_utils import parse_date
import numpy as np
# from ydata_profiling import ProfileReport

log = setup_process_log("uni_process")

def read_input(platform: str, recursive: bool = False) -> pd.DataFrame:
    input_dir = Path(f"f:/data_job_market_repo/data/silver/{platform}")

    parquet_files = list(input_dir.glob("data_*.parquet"))
    if not parquet_files:
        log.warning(f"[{platform}] No parquet files found in {input_dir}")
        return pd.DataFrame()

    if recursive:
        # file parquet files of all dates
        log.info(f"[{platform}] Recursive mode: reading all {len(parquet_files)} files")
        dfs = []
        for f in parquet_files:
            date_str = f.stem.split("_")[1]
            df_part = pd.read_parquet(f)
            log.info(f"[{platform}] Read {len(df_part)} rows from {f.name}")
            dfs.append(df_part)
        df = pd.concat(dfs, ignore_index=True)
        log.info(f"[{platform}] Total rows after concat: {len(df)}")
    else:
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

    'company_name', 'company_logo_url', 'company_external_id',

    'industries', 'industry_category',
    'skills', 'skill_category', 'proficiency_level',

    'extracted_at',
]

print(len(STG_COLS))


# careerviet   = careerviet[(careerviet['is_data_relevant'] == True) & (careerviet['is_processed'] == True)]
# facebook     = facebook[(facebook['is_data_relevant'] == True) & (facebook['is_processed'] == True) & (facebook['is_job_relevant'] == True)]
# itviec       = itviec[(itviec['is_data_relevant'] == True) & (itviec['is_processed'] == True)]
# linkedin     = linkedin[(linkedin['is_data_relevant'] == True) & (linkedin['is_processed'] == True)]
# topcv        = topcv[(topcv['is_data_relevant'] == True) & (topcv['is_processed'] == True)]
# vietnamworks = vietnamworks[(vietnamworks['is_data_relevant'] == True) & (vietnamworks['is_processed'] == True)]

# # only get columns in STG_COLS, redundant columns (in original df) are dropped, extra columns in STG_COLS are defaulted to None
# careerviet   = careerviet.reindex(columns=STG_COLS)
# facebook     = facebook.reindex(columns=STG_COLS)
# itviec       = itviec.reindex(columns=STG_COLS)
# linkedin     = linkedin.reindex(columns=STG_COLS)
# topcv        = topcv.reindex(columns=STG_COLS)
# vietnamworks = vietnamworks.reindex(columns=STG_COLS)

# # print(careerviet.head())

# # union them all
# stg_df = pd.concat([
#     careerviet,
#     facebook,
#     itviec,
#     linkedin,
#     topcv,
#     vietnamworks,
# ], ignore_index=True)

# stg_df.rename(columns={
#     'company_external_id':'external_company_id'
# }, inplace=True)


# for col in stg_df.columns:
#     with open('null_report.txt', 'a') as f:
#         f.write(f'{col}: {stg_df[col].isna().sum()}')
#         f.write('\n')
#         f.write('======================================')
#         f.write('\n')
        

# print(stg_df.dtypes)
# print(stg_df.groupby('platform')[['platform', 'due_date_key']].head())

# print(stg_df[stg_df['city_name'].isna() & (stg_df['platform']=='Linkedin')].head(2))


# filtered_df = stg_df[stg_df['min_salary'].notnull() | stg_df['max_salary'].notnull()]




# # dedup using platform + external_id
# before = len(stg_df)
# stg_df = stg_df.drop_duplicates(subset=["platform", "external_id"], keep="first")
# after = len(stg_df)
# log.info(f"[1] Dedup on platform + external_id: {before} rows → {after} rows (removed {before - after} duplicates)")

# # cast column types
# # external_id → str
# stg_df["external_id"] = stg_df["external_id"].astype(str)

# # due_date_key → apply parse_date first for Facebook/LinkedIn, then cast to Int64
# facebook_linkedin_mask = stg_df["platform"].isin(["Facebook", "LinkedIn"])
# stg_df.loc[facebook_linkedin_mask, "due_date_key"] = (
#     stg_df.loc[facebook_linkedin_mask, "due_date_key"]
#     .apply(lambda x: parse_date(x) if pd.notna(x) else None)
# )
# stg_df["due_date_key"] = pd.to_numeric(stg_df["due_date_key"], errors="coerce").astype("Int64")

# # extracted_at → timestamp
# stg_df["extracted_at"] = pd.to_datetime(stg_df["extracted_at"])

# # min/max_experience → convert years to months, then Int64
# stg_df["min_experience"] = (pd.to_numeric(stg_df["min_experience"], errors="coerce") * 12).round().astype("Int64")
# stg_df["max_experience"] = (pd.to_numeric(stg_df["max_experience"], errors="coerce") * 12).round().astype("Int64")

# # min/max_salary → Int64
# stg_df["min_salary"] = pd.to_numeric(stg_df["min_salary"], errors="coerce").round().astype("Int64")
# stg_df["max_salary"] = pd.to_numeric(stg_df["max_salary"], errors="coerce").round().astype("Int64")

# # company_logo_url → str (nulls preserved)
# stg_df["company_logo_url"] = stg_df["company_logo_url"].where(stg_df["company_logo_url"].isna(), stg_df["company_logo_url"].astype(str))

# log.info(
#     f"[2] Cast columns: external_id → str, due_date_key → Int64 "
#     f"(parse_date applied to {facebook_linkedin_mask.sum()} Facebook/LinkedIn rows), "
#     f"extracted_at → timestamp, min/max_experience → Int64 (years * 12), "
#     f"min/max_salary → Int64, company_logo_url → str (nulls preserved)"
# )

# # rename columns
# stg_df = stg_df.rename(columns={
#     "min_experience": "min_experience_months",
#     "max_experience": "max_experience_months",
# })
# log.info("[3] Renamed min_experience → min_experience_months, max_experience → max_experience_months")

# # null handinling for min/max exp minths
# both_null_mask = stg_df["min_experience_months"].isna() & stg_df["max_experience_months"].isna()
# min_null_mask  = stg_df["min_experience_months"].isna()

# # if min is null (regardless of max) → set to 0
# stg_df.loc[min_null_mask, "min_experience_months"] = 0

# log.info(
#     f"[4] Null handling for min/max_experience_months: "
#     f"{both_null_mask.sum()} rows both null → min set to 0, max left null, "
#     f"{min_null_mask.sum()} total rows with min null → set min to 0"
# )
