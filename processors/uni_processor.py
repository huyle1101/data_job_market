import pandas as pd
pd.set_option('display.max_colwidth', None)
pd.set_option('display.max_columns', None)
import os
import json
from pathlib import Path
from datetime import datetime
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.log_utils import setup_process_log
from shared.processor_utils import parse_date
from shared.testing_utils import validate_stg, dump_rejected
from shared.config import STG_COLS, PROCESS_RECENT_DAYS
from shared.transform_utils import enum_resolver
import numpy as np

log = setup_process_log("uni_processor")

PLATFORMS = ["careerviet", "facebook", "itviec", "linkedin", "topcv", "vietnamworks"]

# name of the state file (one per platform's silver dir) tracking which
# parquet files have already been loaded into Postgres, keyed by date folder
# e.g. {"2026-07-24": ["a.parquet", "b.parquet"], "2026-07-25": ["c.parquet"]}
STATE_FILENAME = "_loaded_files.json"

DATE_DIR_FORMAT = "%Y-%m-%d"

# No real salary is this high in USD. What is wrong depends on where the salary comes from:
# - the job site's own salary fields: the currency label. VietnamWorks sends 20000000-25000000
#   with salaryCurrency = USD for a job it shows as "20tr-25tr" (million VND).
# - read from the text by the language model (LLM_SALARY_PLATFORMS): the amount. "Upto 1800$"
#   became 18000000 USD, "Max 5,000 USD" became 5000000 USD.
MAX_USD_AMOUNT = 1_000_000
LLM_SALARY_PLATFORMS = ["Facebook", "LinkedIn"]


def _load_loaded_files(platform_dir: Path) -> dict:
    """Read the {date_str: [loaded filenames]} map already loaded into Postgres for this platform."""
    state_path = platform_dir / STATE_FILENAME
    if not state_path.exists():
        return {}
    text = state_path.read_text(encoding="utf-8").strip()
    # an interrupted write used to leave an empty file (2026-10-26): nothing recorded yet
    return json.loads(text).get("loaded_files", {}) if text else {}


def _save_loaded_files(platform_dir: Path, loaded: dict):
    """Persist the {date_str: [loaded filenames]} map for this platform."""
    state_path = platform_dir / STATE_FILENAME
    tmp_path = state_path.with_name(state_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps({"loaded_files": loaded}, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(tmp_path, state_path)  # all or nothing: never a half-written file


def _get_date_dirs(input_dir: Path) -> list[Path]:
    """Return the date-named subdirectories (YYYY-MM-DD) under input_dir, sorted ascending."""
    date_dirs = []
    if not input_dir.exists():
        return date_dirs
    for d in input_dir.iterdir():
        if not d.is_dir():
            continue
        try:
            datetime.strptime(d.name, DATE_DIR_FORMAT)
        except ValueError:
            continue
        date_dirs.append(d)
    return sorted(date_dirs, key=lambda d: d.name)


def read_input(platform: str, recursive: bool = False) -> tuple[pd.DataFrame, dict[str, list[Path]]]:
    """Read parquet files from platform's date-partitioned silver dir.

    recursive=False: only read the PROCESS_RECENT_DAYS newest date folders, skipping
    files already loaded into Postgres in a previous run (tracked per date in the state file).
    recursive=True: read every date folder, ignoring the loaded-files state
    (full reload).

    Returns (df, files_by_date) where files_by_date maps date_str -> [Path, ...]
    for the files actually read this run.
    """
    input_dir = Path(f"f:/data_job_market_repo/data/silver/{platform}")

    date_dirs = _get_date_dirs(input_dir)
    if not date_dirs:
        log.warning(f"[{platform}] No date folders found in {input_dir}")
        return pd.DataFrame(), {}

    if not recursive:
        # incremental mode: only look at the newest date folders
        date_dirs = date_dirs[-PROCESS_RECENT_DAYS:]
        already_loaded = _load_loaded_files(input_dir)
    else:
        already_loaded = {}

    files_by_date = {}
    dfs = []
    for date_dir in date_dirs:
        date_str = date_dir.name
        # filenames keep their original timestamped name (no more "data_*"
        # prefix guarantee), so match all parquet files instead of a fixed pattern
        parquet_files = list(date_dir.rglob("*.parquet"))

        if not recursive:
            loaded_names = set(already_loaded.get(date_str, []))
            parquet_files = [f for f in parquet_files if f.name not in loaded_names]

        if not parquet_files:
            log.info(f"[{platform}] [{date_str}] No new parquet files")
            continue

        log.info(f"[{platform}] [{date_str}] Reading {len(parquet_files)} files")
        files_by_date[date_str] = parquet_files
        for f in parquet_files:
            df_part = pd.read_parquet(f)
            log.info(f"[{platform}] [{date_str}] Read {len(df_part)} rows from {f.name}")
            dfs.append(df_part)

    if not dfs:
        log.warning(f"[{platform}] No new parquet files found in {input_dir}")
        return pd.DataFrame(), {}

    df = pd.concat(dfs, ignore_index=True)
    log.info(f"[{platform}] Total rows after concat: {len(df)}")

    return df, files_by_date


def load_platform_data(platforms: list, recursive: bool = True) -> tuple[dict, dict]:
    """Read raw input data for each platform into a dict of {platform: DataFrame},
    plus a dict of {platform: {date_str: [files read]}} so callers can mark them
    as loaded (per date) later."""
    data = {}
    files_used = {}
    for platform in platforms:
        df, files = read_input(platform, recursive=recursive)
        if df.empty:
            continue
        data[platform] = df
        files_used[platform] = files

    # default any platform not set above to an empty DataFrame
    return {platform: data.get(platform, pd.DataFrame()) for platform in platforms}, files_used


def filter_relevant_data(df: pd.DataFrame) -> pd.DataFrame:
    '''filter out processed, data-relevant rows where keyword is not null, only get columns in STG_COLS''' 
    if df.empty:
        return pd.DataFrame(columns=STG_COLS)  
    mask = (df['is_data_relevant'] == True) & (df['is_processed'] == True) & (~df['keyword'].isna())

    if df.loc[0, 'platform'] == 'Facebook':
        mask = mask & (df['is_job_relevant'] == True)

    return df[mask][~df['keyword'].isna()].reindex(columns=STG_COLS)
    # only get columns in STG_COLS, redundant columns (in original df) are dropped, extra columns in STG_COLS are defaulted to None


def filter_all_platforms(data: dict) -> dict:
    """Apply filter_relevant_data to every platform, plus the platform-specific
    due_date_key parsing needed for facebook and linkedin."""
    filtered = {platform: filter_relevant_data(df) for platform, df in data.items()}

    filtered['facebook']['due_date_key'] = filtered['facebook']['due_date_key'].apply(lambda x: parse_date(x))
    filtered['linkedin']['due_date_key'] = filtered['linkedin']['due_date_key'].apply(lambda x: parse_date(x))

    return filtered


def union_platforms(filtered: dict, platforms: list) -> pd.DataFrame:
    """Union (concat) all platform DataFrames into a single staging DataFrame."""
    return pd.concat([filtered[platform] for platform in platforms], ignore_index=True)


def dedup_stg(stg_df: pd.DataFrame) -> pd.DataFrame:
    """Dedup on composite key platform + job_url, keep first occurrence."""
    rows_before_dedup = len(stg_df)
    stg_df = stg_df.drop_duplicates(subset=['platform', 'job_url'], keep='first').reset_index(drop=True)
    log.info(
        f"Dedup [platform+job_url]: {rows_before_dedup} -> {len(stg_df)} "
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
        if col not in df.columns:
            df[col] = pd.NA  # add missing columns with NA values
        if col in int_cols:
            df[col] = pd.to_numeric(df[col], errors='coerce').round().astype('Int64')  # round before cast to avoid truncation
        elif col in datetime_cols:
            df[col] = pd.to_datetime(df[col], errors='coerce', utc=True)
            df[col] = df[col].dt.tz_convert('Asia/Ho_Chi_Minh')
        elif col in bool_cols:
            df[col] = df[col].astype('boolean')
        elif col in title_cols:
            df[col] = df[col].astype('string').str.title()
        elif col in array_cols:
            continue
        else:  # array columns will be cast later
            df[col] = df[col].astype('string')

    return df


def process_range_pair(df: pd.DataFrame, min_col: str, max_col: str) -> pd.DataFrame:
    """Process a min/max column pair (shared logic for salary, experience, etc.).
    If the pair is salary, additionally set is_salary_disclosed and salary_currency.
    """

    # get the label for logging purposes
    label = min_col.replace('min_', '')

    min_null = df[min_col].isna()
    max_null = df[max_col].isna()
    both_null = min_null & max_null

    # shared logic: fix cases where min > max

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


def clean_salary_and_experience(stg_df: pd.DataFrame) -> pd.DataFrame:
    """Treat 0 as 'undefined' for salary, drop invalid currencies, fix impossible USD
    salaries, then fix min/max ordering for both salary and experience."""

    # treat 0 as "undefined" -> convert to None for min/max_salary (applied across all platforms)
    zero_min_salary = stg_df['min_salary'] == 0
    zero_max_salary = stg_df['max_salary'] == 0
    stg_df.loc[zero_min_salary, 'min_salary'] = pd.NA
    stg_df.loc[zero_max_salary, 'max_salary'] = pd.NA
    log.info(
        f"Zero-as-None: min_salary {zero_min_salary.sum()} rows set to None, "
        f"max_salary {zero_max_salary.sum()} rows set to None"
    )

    # clean salary_currency: keep only VND/USD, any other value (e.g. 'LTT', 'LCT', '0') -> None
    valid_currencies = {'VND', 'USD'}
    invalid_currency = ~stg_df['salary_currency'].isin(valid_currencies) & stg_df['salary_currency'].notna()
    log.info(f"Invalid salary_currency values set to None: {invalid_currency.sum()} rows")
    stg_df.loc[invalid_currency, 'salary_currency'] = pd.NA

    # impossible USD salaries, see MAX_USD_AMOUNT
    highest_salary = stg_df[['min_salary', 'max_salary']].max(axis=1)
    impossible_usd = ((stg_df['salary_currency'] == 'USD') & (highest_salary >= MAX_USD_AMOUNT)).fillna(False).astype(bool)
    from_llm = stg_df['platform'].isin(LLM_SALARY_PLATFORMS).astype(bool)

    wrong_label = impossible_usd & ~from_llm
    stg_df.loc[wrong_label, 'salary_currency'] = 'VND'

    # the true amount is unknown here, and no salary is better than a wrong one
    wrong_amount = impossible_usd & from_llm
    stg_df.loc[wrong_amount, ['min_salary', 'max_salary']] = pd.NA

    log.info(
        f"Impossible USD salaries: {wrong_label.sum()} rows relabelled as VND {stg_df.loc[wrong_label, 'external_id'].tolist()}, "
        f"{wrong_amount.sum()} rows cleared {stg_df.loc[wrong_amount, 'external_id'].tolist()}"
    )

    stg_df = process_range_pair(stg_df, 'min_salary', 'max_salary')
    stg_df = process_range_pair(stg_df, 'min_experience', 'max_experience')

    return stg_df


def run(recursive: bool=False) -> tuple[pd.DataFrame, dict]:
    """Run the full silver -> staging union pipeline, validate, and return
    (valid_df, files_used). files_used maps platform -> list of parquet files
    read this run, so the caller can mark them as loaded only after a
    successful Postgres load (all-or-nothing)."""

    data, files_used = load_platform_data(PLATFORMS, recursive=recursive)
    filtered = filter_all_platforms(data)
    stg_df = union_platforms(filtered, PLATFORMS)
    if stg_df.empty:
        # normal on a quiet day: no new files, or no data job in them. The steps below need at least one row.
        # files_used is still returned, so these files are marked as loaded and not read again.
        log.info("No data-relevant rows in the new files, nothing to load")
        return stg_df, files_used

    stg_df = handle_array_column(stg_df)
    stg_df = cast_column_types(stg_df)
    stg_df.rename(columns={'company_external_id': 'external_company_id'}, inplace=True)
    stg_df = clean_salary_and_experience(stg_df)
    stg_df = enum_resolver(stg_df)
    stg_df = dedup_stg(stg_df)

    # validate before loading to DB
    valid_df, rejected_df = validate_stg(stg_df)

    if not rejected_df.empty:
        date_str = pd.Timestamp.now().strftime("%Y%m%d")
        dump_rejected(rejected_df, date_str)
    
    return valid_df, files_used

def load_to_postgres(
    df: pd.DataFrame,
    table_name: str = "stg_jobs",
    schema: str = "staging",
) -> None:
    '''Load valid_df to staging table in Postgres, skip rows whose (platform, job_url) already exist'''
    from sqlalchemy import create_engine, text
    from urllib.parse import quote_plus
    from sqlalchemy import Text, DateTime
    from sqlalchemy.dialects.postgresql import ARRAY
    import uuid

    dtype_map = {
        "city_name": ARRAY(Text()),
        "skills": ARRAY(Text()),
        "skill_category": ARRAY(Text()),
        "proficiency_level": ARRAY(Text()),

        "scraped_at": DateTime(timezone=True),
        "inserted_at": DateTime(timezone=True),
        "extracted_at": DateTime(timezone=True),
    }

    pg_host = os.getenv("DB_HOST")
    pg_port = os.getenv("PG_PORT")
    pg_db = os.getenv("DB_NAME")
    pg_user = os.getenv("DB_USER")
    pg_password = os.getenv("DB_PASSWORD")

    pg_password_enc = quote_plus(pg_password)
    conn_str = f"postgresql+psycopg2://{pg_user}:{pg_password_enc}@{pg_host}:{pg_port}/{pg_db}"

    if df.empty:
        log.info(f"[load_to_postgres] No rows to load into {schema}.{table_name}")
        return

    df = df.copy()
    df['inserted_at'] = pd.Timestamp.now(tz='Asia/Ho_Chi_Minh')

    if 'staging_id' in df.columns:
        df = df.drop(columns=['staging_id']) # let Postgres handle the auto-incrementing primary key

    temp_table = f"_tmp_{table_name}_{uuid.uuid4().hex[:8]}"

    engine = create_engine(conn_str)

    try:
        with engine.begin() as conn:
            df.to_sql(
                temp_table,
                con=conn,
                schema=schema,
                if_exists="replace",
                index=False,
                method="multi",
                chunksize=1000,
                dtype=dtype_map,
            )

            cols = ", ".join([f'"{c}"' for c in df.columns])
            
            # delete after testing
            skipped = conn.execute(text(f'''
                SELECT t."platform", t."job_url"
                FROM "{schema}"."{temp_table}" t
                JOIN "{schema}"."{table_name}" m
                ON m."platform" = t."platform" AND m."job_url" = t."job_url"
            ''')).fetchall()
            log.info(f"[load_to_postgres] {len(skipped)} rows already exist, will be skipped: {skipped}")

            result = conn.execute(text(f'''
                INSERT INTO "{schema}"."{table_name}" ({cols})
                SELECT {cols} FROM "{schema}"."{temp_table}"
                ON CONFLICT ON CONSTRAINT unique_platform_job_url DO NOTHING
            '''))

            inserted = result.rowcount

            conn.execute(text(f'DROP TABLE IF EXISTS "{schema}"."{temp_table}"'))

        log.info(
            f"[load_to_postgres] Loaded {inserted}/{len(df)} rows into {schema}.{table_name} "
            f"({len(df) - inserted} skipped as already existing)"
        )
    except Exception as e:
        log.error(f"[load_to_postgres] Failed to load data into {schema}.{table_name}: {e}")
        raise
    finally:
        engine.dispose()

def mark_loaded(files_used: dict) -> None:
    """Record the silver files of this run as loaded. Call only after load_to_postgres succeeded.
    files_used: {platform: {date_str: [Path, ...]}}"""
    for platform, files_by_date in files_used.items():
        platform_dir = Path(f"f:/data_job_market_repo/data/silver/{platform}")
        already_loaded = _load_loaded_files(platform_dir)
        for date_str, files in files_by_date.items():
            existing = set(already_loaded.get(date_str, []))
            already_loaded[date_str] = sorted(existing | {f.name for f in files})
        _save_loaded_files(platform_dir, already_loaded)
        log.info(f"[{platform}] Marked as loaded: {sum(len(f) for f in files_by_date.values())} files")


if __name__ == "__main__":
    # --all-days: read every date folder (files already loaded are read again; the database skips known jobs)
    valid_df, files_used = run(recursive="--all-days" in sys.argv)
    load_to_postgres(valid_df)  # raises on failure, so nothing below runs if this fails
    mark_loaded(files_used)
