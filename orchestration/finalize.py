"""
finalize.py — Phase C (local)
==============================
Single script covering every platform. Reads the raw results Kaggle produced,
resolves skills/industries against the LOCAL taxonomy (the only place
taxonomy.json ever gets written), merges with any existing silver checkpoint
by external_id, saves to each platform's real silver output path, and
organizes the downloaded Kaggle logs alongside the local process logs.
"""

import os
import shutil
import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared import transform_utils as tu
from shared.log_utils import setup_process_log
from shared.taxonomy import TaxonomyStore

# where kaggle_execute_task pulls Kaggle's /kaggle/working/data/ down to
DOWNLOAD_ROOT = Path("/data_job_market_repo/kaggle_results")
RESULT_DATA_DIR = DOWNLOAD_ROOT / "result_data"
KAGGLE_LOG_DIR = DOWNLOAD_ROOT / "logs"

# same base_dir convention log_utils.py uses (two dirs up from shared/), computed
# from the module's own location so this stays correct regardless of caller cwd
LOG_BASE_DIR = Path(tu.__file__).resolve().parent.parent

# bronze/silver data directory paths. Kept here rather than in shared/config.py
# since finalize.py is currently the only script that resolves a directory from
# a platform name (silver_dir, below) -- bronze_dir is parked here unused for
# now since each processor still hardcodes its own bronze input path, but it's
# grouped with silver_dir so both live in one place once processors are updated
# to import it too.
DATA_ROOT = Path("/data_job_market_repo/data")


def bronze_dir(platform: str) -> Path:
    return DATA_ROOT / "bronze" / platform


def silver_dir(platform: str) -> Path:
    return DATA_ROOT / "silver" / platform


def resolve_taxonomy_for_df(df, skills_store, industries_store, log):
    """Apply resolve_result_taxonomy row-by-row, but only to rows the model
    actually extracted skills/industries for (is_data_relevant + no error)."""
    for idx in df.index:
        if not bool(df.at[idx, "is_data_relevant"]) or df.at[idx, "error_log"]:
            continue
        result = {
            "skills": df.at[idx, "skills"],
            "skill_category": df.at[idx, "skill_category"],
            "proficiency_level": df.at[idx, "proficiency_level"],
            "industries": df.at[idx, "industries"],
            "industry_category": df.at[idx, "industry_category"],
        }
        resolved = tu.resolve_result_taxonomy(result, skills_store, industries_store, log)
        for key, value in resolved.items():
            df.at[idx, key] = value
    return df


def merge_checkpoint(df_existing, df_new, log):
    """Merge by external_id (stable business key) rather than positional index,
    since Phase A re-derives the dataframe fresh from bronze on every run and
    positional indices aren't guaranteed to stay aligned across runs.

    Rows present in df_new overwrite matching external_ids in df_existing.
    Rows only in df_existing (not reprocessed this run) are kept as-is.
    """
    df_existing = df_existing.set_index("external_id", drop=False)
    df_new = df_new.set_index("external_id", drop=False)
    df_existing.update(df_new)
    new_only = df_new.loc[~df_new.index.isin(df_existing.index)]
    if not new_only.empty:
        log.info(f"{len(new_only)} new external_ids not in existing checkpoint, appending.")
    merged = pd.concat([df_existing, new_only]) if not new_only.empty else df_existing
    return merged.reset_index(drop=True)


def archive_kaggle_log(platform: str, date_str: str, log):
    """Copy the downloaded Kaggle log into the same logs/process/{date}/
    directory local process logs use, suffixed to avoid clobbering."""
    src = KAGGLE_LOG_DIR / f"{platform}.log"
    if not src.exists():
        log.warning(f"No Kaggle log found for {platform} at {src}, skipping archive.")
        return
    dest_dir = LOG_BASE_DIR / "logs" / "process" / date_str
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{platform}_kaggle.log"
    shutil.copy2(src, dest)
    log.info(f"Archived kaggle log to {dest}.")


def finalize_one(result_path: Path, skills_store, industries_store):
    # filenames are {platform}_{date}.parquet, platform names have no underscores
    platform, date_str = result_path.stem.split("_", 1)
    log = setup_process_log(platform)
    log.info(f"Finalizing {platform} for {date_str}.")

    df_new = pd.read_parquet(result_path)
    df_new = tu.normalize_output_schema(df_new)
    df_new = resolve_taxonomy_for_df(df_new, skills_store, industries_store, log)

    output_dir = silver_dir(platform)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"data_{date_str}.parquet"

    if tu.has_checkpoint(str(output_path), log):
        df_existing = pd.read_parquet(output_path)
        df_existing = tu.normalize_output_schema(df_existing)
        df_final = merge_checkpoint(df_existing, df_new, log)
    else:
        df_final = df_new

    tu.save(df_final, str(output_path), log)

    not_processed = int((df_final["is_processed"] != True).sum())
    if not_processed > 0:
        log.warning(f"{not_processed} rows still not processed, rerun the pipeline to retry.")
    else:
        log.info("All rows processed, no errors.")

    archive_kaggle_log(platform, date_str, log)
    log.info(f"Saved {len(df_final)} rows to {output_path}.")


def run():
    shared_dir = Path(tu.__file__).resolve().parent
    skills_store = TaxonomyStore(path=str(shared_dir / "skills_taxonomy.json"))
    industries_store = TaxonomyStore(path=str(shared_dir / "industries_taxonomy.json"))

    result_files = sorted(RESULT_DATA_DIR.glob("*.parquet"))
    for result_path in result_files:
        finalize_one(result_path, skills_store, industries_store)

    if skills_store.dirty:
        skills_store.save()
    if industries_store.dirty:
        industries_store.save()

    return len(result_files)


if __name__ == "__main__":
    run()