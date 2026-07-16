import pandas as pd
import pandera as pa
from pandera import Column, DataFrameSchema, Check
from shared.log_utils import setup_testing_log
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
log = setup_testing_log("testing")

# schema definition

STG_SCHEMA = DataFrameSchema(
    columns={
        "platform": Column(pa.String, nullable=False),  # TODO: Check.isin([...]) with the known platform names
        "keyword": Column(pa.String, nullable=True),
        "external_id": Column(pa.String, nullable=False),  # used in dedup key, should never be null
        "job_url": Column(pa.String, nullable=True),  # TODO: Check.str_startswith("http") if always a URL
 
        "title": Column(pa.String, nullable=False),
        "job_description": Column(pa.String, nullable=False),
        "benefits": Column(pa.String, nullable=False),
 
        # --- categorical / title-cased (title_cols in cast_column_types) ---
        "employment_type": Column(pa.String, nullable=True),  # TODO: Check.isin([...])
        "seniority_level": Column(pa.String, nullable=True),  # TODO: Check.isin([...])
        "education_level": Column(pa.String, nullable=True),  # TODO: Check.isin([...])
        "work_type": Column(pa.String, nullable=True),  # TODO: Check.isin([...])
 
        # --- date keys (kept as string upstream, not cast to datetime) ---
        "posted_date_key": Column(pa.String, nullable=True),  # TODO: Check.str_matches(r"^\d{8}$") if format is YYYYMMDD
        "due_date_key": Column(pa.String, nullable=True),  # TODO: same format check as posted_date_key
 
        # --- salary ---
        "min_salary": Column(pa.Int64, nullable=True, checks=Check.ge(0)),
        "max_salary": Column(pa.Int64, nullable=True, checks=Check.ge(0)),
        "is_salary_disclosed": Column(pa.Boolean, nullable=True),
        "salary_currency": Column(pa.String, nullable=True, checks=Check.isin(["VND", "USD"])),
        "salary_unit_text": Column(pa.String, nullable=True),  # TODO: Check.isin([...]) e.g. Month/Year/Hour
 
        "min_experience": Column(pa.Int64, nullable=True, checks=Check.ge(0)),
        "max_experience": Column(pa.Int64, nullable=True, checks=Check.ge(0)),
 
        # --- location ---
        "city_name": Column(pa.String, nullable=True),  # TODO: Check.isin([...]) if a fixed list of cities is expected
 
        # --- company ---
        "company_name": Column(pa.String, nullable=True),
        "company_logo_url": Column(pa.String, nullable=True),
        "external_company_id": Column(pa.String, nullable=True),  # TODO: confirm if this should be nullable=False
 
        # --- industry / skills (currently plain strings; may hold JSON-encoded
        # arrays depending on the source -- see note in cast_column_types about
        # "array columns will be cast later") ---
        "industry": Column(pa.String, nullable=True),
        "industry_category": Column(pa.String, nullable=True),
        "skills": Column(pa.String, nullable=True),  # TODO: revisit once array columns are actually parsed
        "skill_category": Column(pa.String, nullable=True),  # TODO: same as above
        "proficiency_level": Column(pa.String, nullable=True),  # TODO: Check.isin([...])
 
        # --- timestamps ---
        "scraped_at": Column(pa.String, nullable=True),  # kept as string upstream, not cast to datetime
        "extracted_at": Column(pa.DateTime, nullable=True),
    },
    checks=[
        # TODO: add any cross-column / dataframe-level checks here, e.g.
        # Check(lambda df: (df["min_salary"] <= df["max_salary"]).where(
        #     df["min_salary"].notna() & df["max_salary"].notna(), True
        # ), error="min_salary must be <= max_salary"),
    ],
    coerce=False,  # we already cast types in cast_column_types(), so don't silently coerce here
    strict=True,  # catches unexpected/renamed columns that aren't declared above
)


# --------------------------------------------------------------------------
# Validation entrypoint
# --------------------------------------------------------------------------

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
        log.info(f"Validation passed: all {len(stg_df)} rows OK")
        return stg_df, pd.DataFrame(columns=stg_df.columns.tolist() + ["validation_error"])

    except pa.errors.SchemaErrors as err:
        # TODO: build rejected_df from err.failure_cases
        # err.failure_cases has columns: schema_context, column, check, check_number,
        # failure_case, index
        # Typical approach:
        #   1. get the set of failing row indices from err.failure_cases["index"]
        #   2. rejected_df = stg_df.loc[failing_indices].copy()
        #   3. attach a human-readable 'validation_error' summary per row
        #      (e.g. groupby index on err.failure_cases, join column+check+failure_case)
        #   4. valid_df = stg_df.drop(index=failing_indices)

        failing_indices = err.failure_cases["index"].dropna().unique().tolist()

        rejected_df = stg_df.loc[stg_df.index.isin(failing_indices)].copy()
        valid_df = stg_df.loc[~stg_df.index.isin(failing_indices)].copy()

        # TODO: replace this placeholder with a proper per-row error summary
        rejected_df["validation_error"] = "see err.failure_cases for details"

        log.warning(
            f"Validation failed for {len(rejected_df)}/{len(stg_df)} rows "
            f"({len(err.failure_cases)} individual check failures)"
        )

        return valid_df, rejected_df



def dump_rejected(rejected_df: pd.DataFrame, date_str: str) -> None:
    """Write rejected rows to data/staging/_rejected/ for manual review."""
    if rejected_df.empty:
        return

    # TODO: confirm actual output path convention (matches data/staging/ layout)
    out_path = f"data/staging/_rejected/rejected_{date_str}.parquet"
    rejected_df.to_parquet(out_path, index=False)
    log.info(f"Wrote {len(rejected_df)} rejected rows to {out_path}")