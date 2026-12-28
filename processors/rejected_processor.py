import pandas as pd
pd.set_option('display.max_colwidth', None)
pd.set_option('display.max_columns', None)
import os
from pathlib import Path
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import parse_date
from shared.testing_utils import validate_stg, dump_rejected
from shared.config import STG_COLS
from shared.transform_utils import enum_resolver
from processors.uni_processor import clean_salary_and_experience
import numpy as np

input_dir = 'f:/data_job_market_repo/data/staging/rejected'


def read_input(input_dir: str, recursive: bool = False) -> tuple[pd.DataFrame, list[Path]]:
    input_dir = Path(input_dir)

    # use glob for a flat search, rglob only when recursive=True
    glob_func = input_dir.rglob if recursive else input_dir.glob
    parquet_files = [f for f in glob_func("rejected_*.parquet") if ".processed" not in f.name]

    if not parquet_files:
        print(f"No parquet files found in {input_dir}")
        return pd.DataFrame(), []

    def extract_date(f: Path) -> str:
        return f.stem.split("_")[1]

    if recursive:
        print(f"Recursive mode: reading all {len(parquet_files)} files")
        dfs = []
        for f in parquet_files:
            date_str = extract_date(f)
            print(f"Reading file for date: {date_str}")
            df_part = pd.read_parquet(f)
            print(f"Read {len(df_part)} rows from {f.name}")
            dfs.append(df_part)
        df = pd.concat(dfs, ignore_index=True)
        print(f"Total rows after concat: {len(df)}")
    else:
        target_file = max(parquet_files, key=extract_date)
        target_date = extract_date(target_file)
        print(f"Date found: {target_date}")

        df = pd.read_parquet(target_file)
        parquet_files = [target_file]
        print(f"Read {len(df)} rows from {target_file.name}")

    return df, parquet_files



def dedup_stg(stg_df: pd.DataFrame) -> pd.DataFrame:
    """Dedup on composite key platform + external_id, keep first occurrence."""
    rows_before_dedup = len(stg_df)
    stg_df = stg_df.drop_duplicates(subset=['platform', 'external_id'], keep='first').reset_index(drop=True)
    print(
        f"Dedup [platform+external_id]: {rows_before_dedup} -> {len(stg_df)} "
        f"(removed {rows_before_dedup - len(stg_df)})"
    )
    return stg_df


def handle_array_column(df: pd.DataFrame) -> pd.DataFrame:
    import re

    array_cols = [
        "city_name",
        "skills",
        "skill_category",
        "proficiency_level",
    ]

    def to_list(value):
        if isinstance(value, np.ndarray):
            return value.tolist()

        if isinstance(value, (list, tuple)):
            return list(value)

        if pd.isna(value):
            return []

        # 
        values = re.findall(r"['\"]([^'\"]+)['\"]", str(value))
        '''
        Open + close: ['\"] -> contains ' or " with [] means match any of the characters in the brackets (not the brackets themselves)
        
        What we actually want to get: [^'\"]+ -> one or more characters that are not ' or " (the ^ means negation inside the brackets)
        
        '''
        
        return values or [str(value)]

    for col in array_cols:
        df[col] = df[col].apply(to_list)

    return df



def cast_column_types(df: pd.DataFrame) -> pd.DataFrame:
    '''cast all columns in STG_COLS to their appropriate types, used after merging'''
    int_cols = {
        'min_experience',
        'max_experience',
        'min_salary',
        'max_salary',
        'posted_date_key',
        'due_date_key'
    }
    datetime_cols = {'extracted_at', 'scraped_at'}
    bool_cols = {'is_salary_disclosed'}
    title_cols = {'seniority_level', 'salary_unit_text'}
    array_cols = {
        "city_name",
        "skills",
        "skill_category",
        "proficiency_level",
    }

    for col in STG_COLS:
        if col == 'external_company_id':
            continue
        elif col not in df.columns:
            if col == 'company_external_id':
                continue
            df[col] = pd.NA  # add missing columns with NA values
        elif col in int_cols:
            df[col] = pd.to_numeric(df[col], errors='coerce').round().astype('Int64')  # round before cast to avoid truncation
        elif col in datetime_cols:
            df[col] = pd.to_datetime(df[col], errors='coerce')
        elif col in bool_cols:
            df[col] = df[col].astype('boolean')
        elif col in title_cols:
            df[col] = df[col].astype('string').str.title()
        elif col in array_cols:
            continue
        else:  # array columns will be cast later
            df[col] = df[col].astype('string')

    return df


def run(recursive: bool = False) -> tuple[pd.DataFrame, list[Path]]:
    """Run the full silver -> staging union pipeline, validate, and return valid_df."""

    stg_df, source_files = read_input(input_dir, recursive=recursive)
    stg_df.drop('testing_error', axis=1, inplace=True)

    if stg_df.empty:
        return pd.DataFrame(), []

    stg_df = dedup_stg(stg_df)
    stg_df = handle_array_column(stg_df)
    stg_df = cast_column_types(stg_df)
    stg_df = clean_salary_and_experience(stg_df)
    stg_df = enum_resolver(stg_df)

    # validate before loading to DB
    valid_df, rejected_df = validate_stg(stg_df)

    if not rejected_df.empty:
        date_str = pd.Timestamp.now().strftime("%Y%m%d")
        dump_rejected(rejected_df, date_str)
    
    # valid_df['inserted_at'] = pd.Timestamp.now(tz='Asia/Ho_Chi_Minh').tz_localize(None)
    return valid_df, source_files

def mark_files_processed(files: list[Path]) -> None:
    """Rename processed parquet files from *.parquet to *.processed.parquet."""
    for file_path in files:
        if not file_path.exists():
            print(f"Cannot mark missing file as processed: {file_path}")
            continue

        processed_path = file_path.with_name(f"{file_path.stem}_processed{file_path.suffix}")
        counter = 1
        while processed_path.exists():
            processed_path = file_path.with_name(
                f"{file_path.stem}_processed_{counter}{file_path.suffix}"
            )
            counter += 1

        file_path.rename(processed_path)
        print(f"Marked as processed: {processed_path.name}")

def load_to_postgres(
    df: pd.DataFrame,
    table_name: str = "stg_jobs",
    schema: str = "staging",
    if_exists: str = "append",
) -> None:
    '''Load valid_df to staging table in Postgres'''
    from sqlalchemy import create_engine
    from urllib.parse import quote_plus
    from sqlalchemy import Text, DateTime
    from sqlalchemy.dialects.postgresql import ARRAY
    dtype_map = {
        "city_name": ARRAY(Text()),
        "skills": ARRAY(Text()),
        "skill_category": ARRAY(Text()),
        "proficiency_level": ARRAY(Text()),

        "scraped_at": DateTime(timezone=True),
        "inserted_at": DateTime(timezone=True),
        "extracted_at": DateTime(timezone=True),
    }

    pg_host = os.getenv("PG_HOST")
    pg_port = os.getenv("PG_PORT")
    pg_db = os.getenv("DB_NAME")
    pg_user = os.getenv("DB_USER")
    pg_password = os.getenv("DB_PASSWORD")

    # use encode to handle special characters in password
    pg_password_enc = quote_plus(pg_password)

    conn_str = f"postgresql+psycopg2://{pg_user}:{pg_password_enc}@{pg_host}:{pg_port}/{pg_db}"

    if df.empty:
        print(f"[load_to_postgres] Empty DataFrame, load failed: {schema}.{table_name}")
        return
    
    df = df.copy()
    df['inserted_at'] = pd.Timestamp.now(tz='Asia/Ho_Chi_Minh').tz_localize(None)

    engine = create_engine(conn_str)

    try:
        with engine.begin() as conn:
            df.to_sql(
                table_name,
                con=conn,
                schema=schema,
                if_exists=if_exists,
                index=False,
                method="multi",
                chunksize=1000,
                dtype=dtype_map,
            )
        print(f"[load_to_postgres] Loaded {len(df)} rows into {schema}.{table_name}")
    except Exception as e:
        print(f"[load_to_postgres] Failed to load data into {schema}.{table_name}: {e}")
        raise
    finally:
        engine.dispose()

if __name__ == "__main__":
    valid_df, source_files = run(recursive=False)
    load_to_postgres(valid_df)
    mark_files_processed(source_files)