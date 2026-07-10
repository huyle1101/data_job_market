import json
import pandas as pd
from pathlib import Path
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import parse_date
from shared.log_utils import setup_process_log
from shared import transform_utils as tu
import hashlib

PLATFORM = "facebook"
input_base_dir = Path(f"/data_job_market_repo/data/bronze/{PLATFORM}")
kaggle_to_process_dir = Path("/data_job_market_repo/kaggle_to_process")
UNTOUCH_COLS = [
    'platform',
    'posted_date_key',
    'job_url',
    'external_id',
]
CONTEXT_COLS = ['job_description', 'comments']
FILL_NULL_COLS = []

def setup_dirs(recursive=False):
    global target_date, input_dir, export_base
    kaggle_to_process_dir.mkdir(parents=True, exist_ok=True)

    if recursive:
        target_date = sorted(d.name.split("=")[1] for d in input_base_dir.glob("date=*"))
        input_dir = [input_base_dir / f"date={d}" for d in target_date]
        export_base = [kaggle_to_process_dir / f"{PLATFORM}_{d}" for d in target_date]
    else:
        target_date = max(d.name.split("=")[1] for d in input_base_dir.glob("date=*"))
        input_dir = input_base_dir / f"date={target_date}"
        export_base = kaggle_to_process_dir / f"{PLATFORM}_{target_date}"


def _process_one_date(log, date_str, date_input_dir, date_export_base):
    """Read/clean/normalize/export a single date's data. Returns (df_path, meta_path) or None."""
    records = []
    for input_file in date_input_dir.glob("*.jsonl"):
        with open(input_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))


    if not records:
        log.warning(f"No records found for {date_str}, nothing to export.")
        return None
    df = pd.json_normalize(records)

    # drop duplicated posts across platforms
    df = df.drop_duplicates(subset=['job_post_detail'], keep='first')

    # calculate posted_at based on scraped_at and relative_posted_time
    def parse_relative_time(time_str):
        if pd.isna(time_str):
            return pd.Timedelta(0)
        
        value = int(''.join(filter(str.isdigit, time_str)))
        unit = ''.join(filter(str.isalpha, time_str)).lower()
        
        if unit == 'h':
            return pd.Timedelta(hours=value)
        elif unit == 'd':
            return pd.Timedelta(days=value)
        elif unit == 'm':
            return pd.Timedelta(minutes=value)
        return pd.Timedelta(0)

    df['scraped_at'] = pd.to_datetime(df['scraped_at'])

    # only apply above function on null cells of posted_at
    df['posted_at'] = df['posted_at'].fillna(
        df['scraped_at'] - df['relative_posted_time'].apply(parse_relative_time)
    )

    df['posted_date_key'] = df['posted_at'].apply(parse_date).astype(int)

    # filter comments that are potentially job description (more than 50 words)
    df['comments'] = df['comments'].apply(
        lambda x: next((c for c in x if len(c.split()) > 50), None) if isinstance(x, list) else None
    )

    # construct job_url
    df['job_url'] = 'https://www.facebook.com/' + df['post_id']

    df['external_id'] = df['job_url'].apply(
        lambda x: hashlib.md5(x.encode()).hexdigest()[:10]
    )

    df.rename(columns={
        'job_post_detail':'job_description'
    }, inplace=True)

    df = df[['platform', 'job_description', 'comments', 'posted_date_key', 'job_url', 'external_id']]


    config = {"untouch": UNTOUCH_COLS, "context": CONTEXT_COLS, "fill_null": FILL_NULL_COLS}

    # normalize schema + resolve which fields the model must return
    df = tu.normalize_output_schema(df)
    added = tu.add_missing_columns(df, tu.stg_cols)
    if added:
        log.info(f"[{date_str}] Added missing staging columns with none: {added}")
    to_extract, fill_null_fields, llm_fields = tu.resolve_requested_fields(df, config, log)
    check_job_relevance = tu.platform_is_facebook(PLATFORM)

    log.info(f"[{date_str}] Platform={PLATFORM} | check_job_relevance={check_job_relevance}")
    log.info(f"[{date_str}] Fill_null fields needing model: {fill_null_fields}")
    log.info(f"[{date_str}] To_extract columns: {to_extract}")
    log.info(f"[{date_str}] Model will be asked to return: {llm_fields}")

    # export df to a file: parquet (data) + json (run metadata) sharing a base name
    df_export_path = date_export_base.with_suffix(".parquet")
    meta_export_path = date_export_base.with_suffix(".json")
    df.to_parquet(df_export_path, index=False)
    metadata = {
        "platform": PLATFORM,
        "target_date": date_str,
        "config": config,
        "llm_fields": llm_fields,
        "check_job_relevance": check_job_relevance,
        "batch_size": 5,
        "relevance_batch_size": 5,
    }
    meta_export_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    log.info(f"[{date_str}] Exported {len(df)} rows to {df_export_path}")
    return df_export_path, meta_export_path


def run(recursive=False):
    pd.set_option('display.max_colwidth', None)

    log = setup_process_log(PLATFORM)

    # setup dir
    setup_dirs(recursive=recursive)

    if recursive:
        results = {}
        for date_str, date_input_dir, date_export_base in zip(target_date, input_dir, export_base):
            results[date_str] = _process_one_date(log, date_str, date_input_dir, date_export_base)
        return results
    else:
        return _process_one_date(log, target_date, input_dir, export_base)


if __name__ == "__main__":
    run(recursive=True)
