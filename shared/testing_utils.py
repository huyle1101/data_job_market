"""
shared/testing_utils.py

Validation layer for stg_df before it gets loaded into the staging table.
Built on pandera (DataFrame-level, vectorized validation).

Usage (from uni_processor.py or similar):

    from shared.testing_utils import validate_stg

    valid_df, rejected_df = validate_stg(stg_df)
    # -> load valid_df to DB
    # -> dump rejected_df to data/staging/_rejected/ for debugging
"""

import pandas as pd
import pandera as pa
from pandera import Column, DataFrameSchema, Check
from shared.log_utils import setup_testing_log
# from shared.config import STG_COLS  # not used directly here, but keep schema in sync with it

log = setup_testing_log("testing")


# --------------------------------------------------------------------------
# Schema definition
# --------------------------------------------------------------------------
# TODO: fill in one Column(...) entry per column in STG_COLS.
# Group them the same way cast_column_types() does, so the two stay in sync:
#   - int_cols        -> pa.Int64 (nullable)
#   - datetime_cols    -> pa.DateTime (nullable)
#   - bool_cols        -> pa.Boolean (nullable)
#   - title_cols       -> pa.String, maybe Check.isin([...]) for allowed values
#   - everything else  -> pa.String (nullable) unless it's an array column
#
# Example column definitions (replace with the real ones):
#
# "min_salary": Column(pa.Int64, nullable=True, checks=Check.ge(0)),
# "max_salary": Column(pa.Int64, nullable=True, checks=Check.ge(0)),
# "salary_currency": Column(pa.String, nullable=True, checks=Check.isin(["VND", "USD"])),
# "platform": Column(pa.String, nullable=False),
# "external_id": Column(pa.String, nullable=False),
# "extracted_at": Column(pa.DateTime, nullable=True),
# "is_salary_disclosed": Column(pa.Boolean, nullable=True),

STG_SCHEMA = DataFrameSchema(
    columns={
        # TODO: add real column checks here
    },
    checks=[
        # TODO: add any cross-column / dataframe-level checks here, e.g.
        # Check(lambda df: (df["min_salary"] <= df["max_salary"]).where(
        #     df["min_salary"].notna() & df["max_salary"].notna(), True
        # ), error="min_salary must be <= max_salary"),
    ],
    coerce=False,  #  already cast types in cast_column_types(), so don't silently coerce here
    strict=True,  # TODO: set to True once schema covers all STG_COLS, to catch unexpected columns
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