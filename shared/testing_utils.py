import pandas as pd
import pandera.pandas as pa
from pandera import Column, DataFrameSchema, Check
from shared.log_utils import setup_process_log
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.config import (
    PLATFORM_NAMES,
    KEYWORDS,
    EMPLOYMENT_TYPES,
    SENIORITY_LEVELS,
    EDUCATION_LEVELS,
    WORK_TYPES,
    SALARY_CURRENCIES,
    SALARY_UNITS,
    CITY_NAMES,
    INDUSTRY_CATEGORIES,
    SKILL_CATEGORIES,
    PROFICIENCY_LEVELS,
)
log = setup_process_log("uni_processor")


def check_list_elements(allowed_values):
    """Check each value in array columns"""
    def _check(list_value):
        if list_value is None:
            return True  # leave to nullable check
        if not isinstance(list_value, (list, tuple)):
            return False
        return all(item in allowed_values for item in list_value)
    return _check

# schema definition
STG_SCHEMA = DataFrameSchema(
    columns={
        
        # indentifier columns
        "platform": Column(pa.String, nullable=False, checks=Check.isin(PLATFORM_NAMES)),
        "keyword": Column(pa.String, nullable=False, checks=Check.isin(KEYWORDS)),
        "external_id": Column(pa.String, nullable=False),
        "job_url": Column(pa.String, nullable=False),
 
        # free text columns
        "title": Column(pa.String, nullable=False),
        "job_description": Column(pa.String, nullable=False),
        "benefits": Column(pa.String, nullable=True),  # dbml: "Not specified" used in place of null
 
        
        "employment_type": Column(pa.String, nullable=False, checks=Check.isin(EMPLOYMENT_TYPES)),
        "seniority_level": Column(pa.String, nullable=False, checks=Check.isin(SENIORITY_LEVELS)),
        "education_level": Column(pa.String, nullable=False, checks=Check.isin(EDUCATION_LEVELS)),
        "work_type": Column(pa.String, nullable=False, checks=Check.isin(WORK_TYPES)),
 
        # date key columns (YYYYMMDD)
        "posted_date_key": Column(pd.Int64Dtype(), nullable=False, checks=Check.in_range(10_000_000, 99_999_999)),
        "due_date_key": Column(pd.Int64Dtype(), nullable=True, checks=Check.in_range(10_000_000, 99_999_999)),
 
        # salary columns
        "min_salary": Column(pd.Int64Dtype(), nullable=True, checks=Check.ge(0)),
        "max_salary": Column(pd.Int64Dtype(), nullable=True, checks=Check.ge(0)),
        "is_salary_disclosed": Column(pa.Bool, nullable=False),
        "salary_currency": Column(pa.String, nullable=True, checks=Check.isin(SALARY_CURRENCIES)),
        "salary_unit_text": Column(pa.String, nullable=True, checks=Check.isin(SALARY_UNITS)),  # still title-cased upstream, values unaffected by the bug
 
        # experience columns
        "min_experience": Column(pd.Int64Dtype(), nullable=True, checks=Check.ge(0)),
        "max_experience": Column(pd.Int64Dtype(), nullable=True, checks=Check.ge(0)),
 
        # company columns
        "company_name": Column(pa.String, nullable=True),
        "company_logo_url": Column(pa.String, nullable=True),
        "external_company_id": Column(pa.String, nullable=True),
    
        # industry columns
        "industry": Column(pa.String, nullable=True),
        "industry_category": Column(pa.String, nullable=False, checks=Check.isin(INDUSTRY_CATEGORIES)),
        
        # location columns
        "city_name": Column(object, nullable=False,checks=Check(check_list_elements(CITY_NAMES), element_wise=True, error="city_name must be a list of valid city names")),
        
        # array columns will be casted later in dbt
        "skills": Column(pa.Object, nullable=False), 
        "skill_category": Column(object, nullable=False,checks=Check(check_list_elements(SKILL_CATEGORIES), element_wise=True, error="skill_category must be a list of valid skill categories")),
        "proficiency_level": Column(object, nullable=False, checks=Check(check_list_elements(PROFICIENCY_LEVELS), element_wise=True, error="proficiency_level must be a list of valid proficiency levels")),
 
        # timestamp columns
        "scraped_at": Column(pa.DateTime, nullable=False),
        "extracted_at": Column(pa.DateTime, nullable=False), 
        # "inserted_at": Column(pa.DateTime, nullable=True) # null at this stage, will be filled in uni_processor.py before loading to postgres
    },
    
    
    # cross-column checks
    checks=[
        Check(
            lambda df: (df["min_salary"] <= df["max_salary"]).where(
                df["min_salary"].notna() & df["max_salary"].notna(), True
            ),
            error="min_salary must be <= max_salary",
        ),
        Check(
            lambda df: (df["min_experience"] <= df["max_experience"]).where(
                df["min_experience"].notna() & df["max_experience"].notna(), True
            ),
            error="min_experience must be <= max_experience",
        ),
        Check(
            lambda df: df.apply(
                lambda row: len(row["skills"]) == len(row["skill_category"]) == len(row["proficiency_level"]),
                axis=1
            ),
            error="skills, skill_category, and proficiency_level must have the same length",
        ),

    ],
    coerce=True,  # cast columns to the specified types (e.g. int, datetime) before validation
    strict=True,  # catches unexpected/renamed columns that aren't declared above
)


# validation functions

def validate_stg(stg_df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Validate stg_df against STG_SCHEMA.
 
    Returns:
        valid_df:    rows that passed all checks, ready to load to staging DB
        rejected_df: rows that failed at least one check, with an extra
                     'validation_error' column describing why (for debugging)
    """
    try:
        # lazy=True -> collect ALL schema errors in one pass instead of
        # stopping at the first failure
        STG_SCHEMA.validate(stg_df, lazy=True)
        log.info(f"Validation passed: all {len(stg_df)} rows conform to STG_SCHEMA")
        return stg_df, pd.DataFrame(columns=stg_df.columns.tolist() + ["testing_error"])
 
    except pa.errors.SchemaErrors as err:
        failure_cases = err.failure_cases
        # failure_cases columns: schema_context, column, check, check_number,failure_case, index
        '''
        schema_context     column            check                          failure_case  index
        Column             salary_currency   isin(['VND', 'USD'])           EUR           2
        Column             min_salary        greater_than_or_equal_to(0)    -100          4
        DataFrameSchema    debug_notes       column_in_schema               debug_notes   NaN
        
        '''
        
 
        row_level = failure_cases[failure_cases["index"].notna()].copy()
        df_level = failure_cases[failure_cases["index"].isna()]
 
        # if there is df_level error, log these separately -- they usually indicate a schema-vs-data
        if not df_level.empty:
            for _, r in df_level.iterrows(): # iterrows() returns (index, row) tuples, but index is NaN for df-level errors so we ignore it
                log.warning(
                    f"Dataframe-level validation issue: column={r['column']} "
                    f"check={r['check']} failure_case={r['failure_case']}"
                )
 
        # deal with row level errors
        failed_indices = row_level["index"].unique().tolist()
 
        rejected_df = stg_df.loc[stg_df.index.isin(failed_indices)].copy()
        valid_df = stg_df.loc[~stg_df.index.isin(failed_indices)].copy()
 
        # build error log column
        row_level["failure_text"] = row_level.apply(
            lambda r: f"column={r['column']} check={r['check']} got={r['failure_case']}",
            axis=1,
        )
        
        # group by index to combine multiple failures for the same row into a single string
        error_summary = row_level.groupby("index")["failure_text"].apply(" | ".join)
 
        rejected_df["testing_error"] = rejected_df.index.map(error_summary)
 
        log.warning(
            f"Validation failed for {len(rejected_df)}/{len(stg_df)} rows "
            f"({len(failure_cases)} individual check failures)"
        )
 
        return valid_df, rejected_df



def dump_rejected(rejected_df: pd.DataFrame, date_str: str) -> None:
    """Write rejected rows to data/staging/_rejected/ for manual review."""
    if rejected_df.empty:
        return

    out_path = f"f:/data_job_market_repo/data/staging/rejected/rejected_{date_str}.parquet"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    rejected_df.to_parquet(out_path, index=False)
    log.info(f"Wrote {len(rejected_df)} rejected rows to {out_path}")