import pandas as pd
pd.set_option('display.max_colwidth', None)
pd.set_option('display.max_columns', None)
import os
from pathlib import Path
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.log_utils import setup_process_log
from shared.processor_utils import parse_date
from shared.config import STG_COLS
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
            log.info(f"[{platform}] Reading file for date: {date_str}")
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
    df = read_input(platform, recursive=True)
    if not df.empty:
        continue
    globals()[platform] = df # turn platform string into a global var 
    
careerviet =  globals().get("careerviet", pd.DataFrame())
facebook = globals().get("facebook", pd.DataFrame())
itviec = globals().get("itviec", pd.DataFrame())
linkedin = globals().get("linkedin", pd.DataFrame())
topcv = globals().get("topcv", pd.DataFrame())
vietnamworks = globals().get("vietnamworks", pd.DataFrame())

def filter_relevant_data(df: pd.DataFrame) -> pd.DataFrame:
    '''filter out processed, data-relevant rows, only get columns in STG_COLS'''
    mask = (df['is_data_relevant'] == True) & (df['is_processed'] == True)

    if df.loc[0, 'platform'] == 'Facebook':
        mask = mask & (df['is_job_relevant'] == True)

    return df[mask][~df['keyword'].isna()].reindex(columns=STG_COLS)
    # only get columns in STG_COLS, redundant columns (in original df) are dropped, extra columns in STG_COLS are defaulted to None

def cast_column_types(df: pd.DataFrame) -> pd.DataFrame:
    '''cast all columns in STG_COLS to their appropriate types, used after merging'''
    int_cols = {
        'min_experience',
        'max_experience',
        'min_salary',
        'max_salary',
        'months_of_experience'
    }
    datetime_cols = {'extracted_at'}
    bool_cols = {'is_salary_negotiable'}
    title_cols = {'keyword', 'employment_type', 'seniority_level', 'education_level', 'work_type', 'salary_unit_text'}

    for col in STG_COLS:
        if col not in df.columns:
            df[col] = pd.NA  # add missing columns with NA values
        if col in int_cols:
            df[col] = pd.to_numeric(df[col], errors='coerce').astype('Int64')
        elif col in datetime_cols:
            df[col] = pd.to_datetime(df[col], errors='coerce')
        elif col in bool_cols:
            df[col] = df[col].astype('boolean')
        elif col in title_cols:
            df[col] = df[col].astype('string').str.title()
        else: # array columns will be cast later
            df[col] = df[col].astype('string')

    return df

careerviet    = filter_relevant_data(careerviet)
facebook      = filter_relevant_data(facebook)
facebook['due_date_key'] = facebook['due_date_key'].apply(lambda x: parse_date(x))
itviec        = filter_relevant_data(itviec)
linkedin      = filter_relevant_data(linkedin)
linkedin['due_date_key'] = linkedin['due_date_key'].apply(lambda x: parse_date(x))
topcv         = filter_relevant_data(topcv)
vietnamworks  = filter_relevant_data(vietnamworks)

# union them all
stg_df = pd.concat([
    careerviet,
    facebook,
    itviec,
    linkedin,
    topcv,
    vietnamworks,
], ignore_index=True)

stg_df = cast_column_types(stg_df)

stg_df.rename(columns={
    'company_external_id':'external_company_id'
}, inplace=True)

def process_range_pair(df: pd.DataFrame, min_col: str, max_col: str) -> pd.DataFrame:
    """Process a min/max column pair (shared logic for salary, experience, etc.).
    If the pair is salary, additionally set is_salary_disclosed and salary_currency.
    """
    
    # get the label for logging purposes
    label = min_col.replace('min_', '')
 
    min_null = df[min_col].isna()
    max_null = df[max_col].isna()
    both_null = min_null & max_null
 
    # shared logic: fix case min > max
    
    # check for rows where min > max, and not both null
    invalid_range = (~min_null) & (~max_null) & (df[min_col] > df[max_col])
 
    # if max is 0, set it to None
    zero_max = invalid_range & (df[max_col] == 0)
    df.loc[zero_max, max_col] = None
 
    # if max is not 0, swap min and max
    swap_case = invalid_range & (df[max_col] > 0)
    df.loc[swap_case, [min_col, max_col]] = df.loc[swap_case, [max_col, min_col]].values
 
    log.info(f"[{label}] both_null: {both_null.sum()}")
    log.info(f"[{label}] invalid_range (min>max): {invalid_range.sum()}")
    log.info(f"[{label}] zero_max fixed (set None): {zero_max.sum()}")
    log.info(f"[{label}] swapped min/max: {swap_case.sum()}")
 
    if min_col == 'min_salary':
        df.loc[both_null, 'is_salary_disclosed'] = False
        df.loc[both_null, 'salary_currency'] = None
        df.loc[~both_null, 'is_salary_disclosed'] = True
 
    return df

stg_df = process_range_pair(stg_df, 'min_salary', 'max_salary')
stg_df = process_range_pair(stg_df, 'min_experience', 'max_experience')


# print(stg_df[stg_df['city_name'].isna() & (stg_df['platform']=='Linkedin')].head(2))


# filtered_df = stg_df[stg_df['min_salary'].notnull() | stg_df['max_salary'].notnull()]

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
