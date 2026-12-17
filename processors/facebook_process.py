import json
import pandas as pd
from pathlib import Path
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import parse_date
from shared.log_utils import setup_process_log
from shared.config import PROCESS_RECENT_DAYS
from shared import transform_utils as tu
import hashlib
from datetime import datetime

PLATFORM = "facebook"
log = setup_process_log(PLATFORM)
input_base_dir = Path(f"f:/data_job_market_repo/data/bronze/{PLATFORM}")
extraction_to_process_dir = Path("f:/data_job_market_repo/extraction_to_process")
UNTOUCH_COLS = [
    'platform',
    'posted_date_key',
    'job_url',
    'external_id',
    'scraped_at'
]
CONTEXT_COLS = ['job_description', 'comments']
FILL_NULL_COLS = []

STATE_FILENAME = "_processed_files.json"
def _load_processed_files(date_input_dir: Path) -> set:
    state_path = date_input_dir / STATE_FILENAME
    if not state_path.exists():
        return set()
    text = state_path.read_text(encoding="utf-8").strip()
    # an interrupted write used to leave an empty file (2026-10-26): nothing recorded yet
    return set(json.loads(text).get("processed_files", [])) if text else set()

def _save_processed_files(date_input_dir: Path, processed: set):
    state_path = date_input_dir / STATE_FILENAME
    tmp_path = state_path.with_name(state_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps({"processed_files": sorted(processed)}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(tmp_path, state_path)  # all or nothing: never a half-written file


def setup_dirs(recursive=False):
    global target_date, input_dir, export_base
    extraction_to_process_dir.mkdir(parents=True, exist_ok=True)

    if recursive:
        target_date = sorted(d.name.split("=")[1] for d in input_base_dir.glob("date=*"))
        log.info(f"Date found: {' '.join(target_date)}")
        input_dir = [input_base_dir / f"date={d}" for d in target_date]
        export_base = [extraction_to_process_dir / f"{PLATFORM}_{d}" for d in target_date]
    else:
        # the newest date folders only: a day whose run failed is caught up by the next run
        target_date = sorted(d.name.split("=")[1] for d in input_base_dir.glob("date=*"))[-PROCESS_RECENT_DAYS:]
        log.info(f"Date found: {' '.join(target_date)}")
        input_dir = [input_base_dir / f"date={d}" for d in target_date]
        export_base = [extraction_to_process_dir / f"{PLATFORM}_{d}" for d in target_date]


def _process_one_date(log, date_str, date_input_dir, date_export_base):
    """Read/clean/normalize/export a single date's data. Returns (df_path, meta_path) or None."""
    records = []
    already_processed = _load_processed_files(date_input_dir)
    new_files = [f for f in date_input_dir.glob("*.jsonl") if f.name not in already_processed]

    if not new_files:
        log.info(f"[{date_str}] No new files to process, skipping")
        return None

    for input_file in new_files:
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

    df['posted_date_key'] = df['posted_at'].apply(parse_date)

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

    df = df[['platform', 'job_description', 'comments', 'posted_date_key', 'job_url', 'external_id', 'scraped_at']]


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
    run_ts = datetime.now().strftime("%H%M%S")
    df_export_path = date_export_base.parent / f"{date_export_base.name}_{run_ts}.parquet"
    meta_export_path = date_export_base.parent / f"{date_export_base.name}_{run_ts}.json" 
    df.to_parquet(df_export_path, index=False)
    metadata = {
        "platform": PLATFORM,
        "target_date": date_str,
        "config": config,
        "llm_fields": llm_fields,
        "check_job_relevance": check_job_relevance,
    }
    meta_export_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        
    _save_processed_files(date_input_dir, already_processed | {f.name for f in new_files})

    log.info(f"[{date_str}] Exported {len(df)} rows to {df_export_path}")
    return df_export_path, meta_export_path


def run(recursive=False):
    """recursive=False: the PROCESS_RECENT_DAYS newest date folders. recursive=True: every date folder.
    Either way, files already listed in a folder's _processed_files.json are skipped."""
    setup_dirs(recursive=recursive)
    results = {}
    for date_str, date_input_dir, date_export_base in zip(target_date, input_dir, export_base):
        results[date_str] = _process_one_date(log, date_str, date_input_dir, date_export_base)
    return results


if __name__ == "__main__":
    run(recursive="--all-days" in sys.argv)
