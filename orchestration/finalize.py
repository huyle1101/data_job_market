import os
import shutil
import sys
from datetime import date
from pathlib import Path
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared import transform_utils as tu
from shared.log_utils import setup_process_log, setup_orchestration_log
from shared.taxonomy import TaxonomyStore
from datetime import date, datetime



DOWNLOAD_ROOT = Path("f:/data_job_market_repo/kaggle_results")
RESULT_DATA_DIR = DOWNLOAD_ROOT / "result_data"
KAGGLE_LOG_DIR = DOWNLOAD_ROOT / "logs"
ORCHESTRATION_LOG_SRC = DOWNLOAD_ROOT / "job-market-run-extraction.log"

LOG_BASE_DIR = Path(tu.__file__).resolve().parent.parent  # 2 levels above where tu is
PROCESS_LOG_DIR = LOG_BASE_DIR / "logs" / "process"
ORCHESTRATION_LOG_DIR = LOG_BASE_DIR / "logs" / "orchestration"

DATA_ROOT = Path("f:/data_job_market_repo/data")


def bronze_dir(platform: str) -> Path:
    return DATA_ROOT / "bronze" / platform


def silver_dir(platform: str) -> Path:
    return DATA_ROOT / "silver" / platform


def get_max_date_dir(base_dir: Path) -> Path:
    """Return the existing subdirectory of base_dir with the lexicographically
    greatest name (YYYY-MM-DD strings sort correctly). If base_dir has no
    subdirectories yet, create and return one named with today's date."""
    base_dir.mkdir(parents=True, exist_ok=True)
    date_dirs = [d for d in base_dir.iterdir() if d.is_dir()]
    if not date_dirs:
        target = base_dir / date.today().isoformat()
        target.mkdir(parents=True, exist_ok=True)
        return target
    return max(date_dirs, key=lambda d: d.name)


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
            "industry": df.at[idx, "industry"],
            "industry_category": df.at[idx, "industry_category"],
        }
        resolved = tu.resolve_result_taxonomy(result, skills_store, industries_store, log)
        for key, value in resolved.items():
            df.at[idx, key] = value
    return df


def archive_kaggle_log(platform: str, log):
    """Append the downloaded Kaggle log content for `platform` onto the
    platform's log file inside the latest (max date) logs/process/ directory."""
    src = KAGGLE_LOG_DIR / f"{platform}.log"
    if not src.exists():
        log.warning(f"No Kaggle log found for {platform} at {src}, skipping archive")
        return
    destination_dir = get_max_date_dir(PROCESS_LOG_DIR)
    dest = destination_dir / f"{platform}.log"
    with open(src, "r", encoding="utf-8", errors="replace") as f_src:
        content = f_src.read()
    with open(dest, "a", encoding="utf-8") as f_dest:
        f_dest.write(content)
    log.info(f"Appended kaggle log for {platform} to {dest}")

    # content has been merged into the process log, remove the source so
    # kaggle_results/logs is cleared out after this run
    src.unlink()
    log.info(f"Removed processed source log {src}")


def archive_orchestration_log(log):
    """Move kaggle_results/job-market-run-extraction.log into the latest
    (max date) logs/orchestration/ directory."""
    if not ORCHESTRATION_LOG_SRC.exists():
        log.warning(f"No orchestration log found at {ORCHESTRATION_LOG_SRC}, skipping")
        return
    destination_dir = get_max_date_dir(ORCHESTRATION_LOG_DIR)
    dest = destination_dir / ORCHESTRATION_LOG_SRC.name
    shutil.move(str(ORCHESTRATION_LOG_SRC), str(dest))
    log.info(f"Moved orchestration log to {dest}")


def finalize_one(result_path: Path, skills_store, industries_store):
    """Finalize one platform's extraction result: normalize schema, resolve
    taxonomy, drop unprocessed rows, and write the cleaned df to
    silver_dir/{platform}/{date}/data_{date}_{hhmmss}.parquet. Also archives
    the corresponding Kaggle log, then removes the source result file."""
    # filenames are {platform}_{date}.parquet or {platform}_{date}_{hhmmss}.parquet
    # platform names have no underscores

    parts = result_path.stem.split("_")  # .stem gets the filename without the extension
    platform = parts[0]
    date_str = parts[1]
    run_ts = parts[2] if len(parts) > 2 else datetime.now().strftime("%H%M%S")

    log = setup_process_log(platform)
    log.info(f"Finalizing {platform} for {date_str} (run {run_ts})")

    df_new = pd.read_parquet(result_path)
    df_new = tu.normalize_output_schema(df_new)
    df_new = resolve_taxonomy_for_df(df_new, skills_store, industries_store, log)

    not_processed = int((df_new["is_processed"] != True).sum())
    if not_processed > 0:
        log.warning(f"{not_processed} rows still not processed, dropped")
        df_new = df_new[df_new['is_processed'] == True]
    else:
        log.info("All rows processed, no errors")

    # put the result file into silver folder, filename always carries hhmmss
    output_dir = silver_dir(platform) / date_str
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{platform}_{date_str}_{run_ts}.parquet"

    df_new.to_parquet(str(output_path))

    archive_kaggle_log(platform, log)
    log.info(f"Saved {len(df_new)} rows to {output_path}.")

    # source parquet has now been transformed into the silver output, so
    # remove it from result_data to avoid reprocessing it on the next run
    result_path.unlink()
    log.info(f"Removed processed source file {result_path}")


def run():
    shared_dir = Path(tu.__file__).resolve().parent
    skills_store = TaxonomyStore(path=str(shared_dir / "skills_taxonomy.json"))
    industries_store = TaxonomyStore(path=str(shared_dir / "industries_taxonomy.json"))

    result_files = sorted(RESULT_DATA_DIR.glob("*.parquet"))
    for result_path in result_files:
        finalize_one(result_path, skills_store, industries_store)

    orchestration_log = setup_process_log("orchestration")
    archive_orchestration_log(orchestration_log)

    # check if taxnomy stores have changes and save them
    if skills_store.dirty:
        skills_store.save()
    if industries_store.dirty:
        industries_store.save()

    return len(result_files)


if __name__ == "__main__":
    run()