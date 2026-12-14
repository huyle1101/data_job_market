from __future__ import annotations

import os
import signal
import subprocess
import ctypes
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.log_utils import setup_orchestration_log, create_run_dir, get_run_log_dir
create_run_dir()  # create a new run directory for this execution
from shared.backup_utils import run_backup_step
from prefect import flow, task
from prefect.task_runners import ThreadPoolTaskRunner # decides how tasks should run (consequently, in parrallel, etc.)

from kaggle_orchestrator import (
    upload_dataset_task,
    push_kernel_task,
    poll_status_task,
    pull_output_task,
)
from finalize import run as run_finalize
from processors.uni_processor import run as run_uni_processor, load_to_postgres
from jarvis.migration.chunking_and_insert import main as chunking_and_insert
from jarvis.migration.backfill_embedding import main as backfill_embeddings

log = setup_orchestration_log()


ROOT_DIR = Path(r"F:\data_job_market_repo")

MAX_PARALLEL_SCRIPTS = 6
CRAWL_SCRIPT_TIMEOUT_SECONDS = 1 * 60 * 60


def kill_process_tree(pid: int) -> None:
    '''terminate a sub-process (a crawling script - the process is this orchestrator script) and its entire process tree - used to terminate crawling scripts if they reach their timeout '''
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(pid)], # /F = forced kill, /T - kill process tree
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, # hide outputs and errors of taskkill command
        check=False, # don't raise error if taskkill fails
    )

def crawler_finished(crawl_script_name: str) -> bool:
    """True if this run's crawler log says the script got to its end."""
    from shared.run_report import FINISHED, read_log

    source = "vietnamworks" if crawl_script_name == "vnw_api.py" else crawl_script_name.removesuffix("_nodriver.py")
    log_file = get_run_log_dir("crawling") / f"{source}.log"
    return log_file.exists() and any(FINISHED.match(message) for _, _, message in read_log(log_file))


CRAWL_SCRIPT_DIR = ROOT_DIR / "nodriver_scripts"

CRAWL_SCRIPTS = [
    "careerviet_nodriver.py",
    "facebook_nodriver.py",
    "itviec_nodriver.py",
    "linkedin_nodriver.py",
    "topcv_nodriver.py",
    "vnw_api.py",
]

# define a task
@task(
    name="Run crawler scripts",
    retries=0,
    timeout_seconds=CRAWL_SCRIPT_TIMEOUT_SECONDS + 300, # 300s extra time is for the sub-processes to be thoroughly killed and cleaned
)
def run_crawler_scripts(crawl_script_name: str) -> dict:

    crawl_script_path = CRAWL_SCRIPT_DIR / crawl_script_name

    env = os.environ.copy() # copy environment variables for the child script
    env["PYTHONUNBUFFERED"] = "1" # force a sub script to stream their log in real-time
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    command = [sys.executable, str(crawl_script_path)] # make sure scripts in crawl_script_path is executed by the right interpreter

    log.info(f"Starting script: {crawl_script_name}")
    log.info(f"Command: {' '.join(command)}")
    log.info(f"CWD: {ROOT_DIR}")

    log.info(f"START {crawl_script_name}") # flush=True forces the script to stream their log in real-time

    start_time = time.time()

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP # gather a process and its sub-processes to form a group so that kill_process_tree can work better

    # Popen used to run other Python scripts, terminal commands, or independent child processes
    process = subprocess.Popen(
        command,
        cwd=str(ROOT_DIR),
        env=env,
        text=True,
        creationflags=creationflags,
    )

    try:
        return_code = process.wait(timeout=CRAWL_SCRIPT_TIMEOUT_SECONDS) # wait for 6 crawling scripts to finish their run before returning exit code, would return exit code right after make a process run if not waits

    # prevent the script from running for more than CRAWL_SCRIPT_TIMEOUT_SECONDS
    except subprocess.TimeoutExpired:
        elapsed = time.time() - start_time

        log.error(
            f"Timeout: {crawl_script_name} exceeded "
            f"{CRAWL_SCRIPT_TIMEOUT_SECONDS / 60:.0f} minutes. Killing process tree..."
        )

        kill_process_tree(process.pid)

        
        crawl_result = {
            "script": crawl_script_name,
            "status": "timeout",
            "message": "Reached maximum allowed runtime, auto termination triggered",
            "elapsed_seconds": round(elapsed, 1),
        }
        
        return crawl_result

    elapsed = time.time() - start_time

    log.info(f"END {crawl_script_name}")

    note = ""
    if return_code != 0 and crawler_finished(crawl_script_name):
        # Python often crashes (3221225477, access violation) while closing the browser,
        # after every job has been saved. That is not a failed crawl.
        note = f"exit code {return_code} after finishing"
        log.warning(f"{crawl_script_name}: {note}, counted as success")
    elif return_code != 0:
        raise RuntimeError(
            f"{crawl_script_name} failed with return code {return_code}"
            f". Elapsed: {elapsed:.1f}s"
        )
    # this error is packed into the Future object and will explode when future.result() is called
    
     
    log.info(f"Finished script: {crawl_script_name} in {elapsed:.1f}s")

    crawl_result = {
        "script": crawl_script_name,
        "status": "success",
        "elapsed_seconds": round(elapsed, 1),
    }
    if note:
        crawl_result["note"] = note
    
    return crawl_result


PROCESS_SCRIPT_DIR = ROOT_DIR / "processors"

PROCESS_SCRIPTS = [
    "careerviet_process.py",
    "facebook_process.py",
    "itviec_process.py",
    "linkedin_process.py",
    "topcv_process.py",
    "vietnamworks_process.py",
]

PROCESS_SCRIPT_TIMEOUT_SECONDS = 10 * 60


@task(
    name="Run process scripts",
    retries=0,
    timeout_seconds=PROCESS_SCRIPT_TIMEOUT_SECONDS + 120
)
def run_process_scripts(process_script_name: str) -> dict:
    process_script_path = PROCESS_SCRIPT_DIR / process_script_name

    env = os.environ.copy() 
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"


    command = [sys.executable, str(process_script_path)]

    log.info(f"Starting script: {process_script_name}")
    log.info(f"Command: {' '.join(command)}")
    log.info(f"CWD: {ROOT_DIR}")

    log.info(f"START {process_script_name}")

    start_time = time.time()

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP

    process = subprocess.Popen(
        command,
        cwd=str(ROOT_DIR),
        env=env,
        text=True,
        creationflags=creationflags,
    )

    try:
        return_code = process.wait(timeout=PROCESS_SCRIPT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        elapsed = time.time() - start_time
        log.error(f"Timeout: {process_script_name} exceeded {PROCESS_SCRIPT_TIMEOUT_SECONDS/60:.0f} minutes. Killing...")
        kill_process_tree(process.pid)
        process_result = {
            "script": process_script_name,
            "status": "timeout",
            "message": "Reached maximum allowed runtime, auto termination triggered",
            "elapsed_seconds": round(elapsed, 1),
        }
        
        return process_result

    elapsed = time.time() - start_time

    log.info(f"END {process_script_name}")

    if return_code != 0:
        raise RuntimeError(
            f"{process_script_name} failed with return code {return_code}"
            f". Elapsed: {elapsed:.1f}s"
        )

    log.info(f"Finished process script: {process_script_name} in {elapsed:.1f}s")

    process_result = {
        "script": process_script_name,
        "status": "success",
        "elapsed_seconds": round(elapsed, 1),
    }
    
    return process_result

@task(
    name="Run finalize",
    retries=0,
)
def run_finalize_task() -> dict:
    log.info("Starting finalize (silver write + log archiving)")
    try:
        num_files = run_finalize()
        log.info(f"Finalize finished. Processed {num_files} result files")
        return {"stage": "finalize", "status": "success", "processed_files": num_files}
    except Exception as e:
        log.error(f"Finalize failed. Error: {e}")
        return {"stage": "finalize", "status": "failed", "error": str(e)}

@task(
    name="Run staging load (uni_processor -> Postgres)",
    retries=0,
)
def run_staging_task() -> dict:
    log.info("Starting staging union + load to Postgres")
    try:
        valid_df, files_used = run_uni_processor(recursive=False)
        load_to_postgres(valid_df)
        return {"stage": "staging", "status": "success", "rows_loaded": len(valid_df)}
    except Exception as e:
        log.error(f"Staging task failed. Error: {e}")
        return {"stage": "staging", "status": "failed", "error": str(e)}


DBT_PROJECT_DIR = ROOT_DIR / "dbt_folder"
DBT_TIMEOUT_SECONDS = 10 * 60

@task(
    name="Run dbt build",
    log_prints=True,
    retries=0,
    timeout_seconds=DBT_TIMEOUT_SECONDS + 60,
)
def run_dbt_build() -> dict:

    if not (DBT_PROJECT_DIR / "dbt_project.yml").exists():
        raise FileNotFoundError(
            f"dbt_project.yml not found in: {DBT_PROJECT_DIR}"
        )

    dbt_exe = Path(sys.executable).with_name("dbt.exe")
    dbt_command = str(dbt_exe) if dbt_exe.exists() else "dbt"

    command = [
        dbt_command,
        "build",
        "--project-dir",
        str(DBT_PROJECT_DIR),
        "--exclude",
        "tag:static",
    ]

    log.info(f"Starting dbt build: {' '.join(command)}")

    start_time = time.time()
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    preexec_fn = None

    process = subprocess.Popen(
        command,
        cwd=str(DBT_PROJECT_DIR),
        env=os.environ.copy(),
        text=True,
        creationflags=creationflags,
        preexec_fn=preexec_fn,
    )

    try:
        return_code = process.wait(timeout=DBT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        kill_process_tree(process.pid)
        raise TimeoutError(
            f"dbt build timed out after {DBT_TIMEOUT_SECONDS / 60:.0f} minutes"
        )

    elapsed = time.time() - start_time

    if return_code != 0:
        raise RuntimeError(
            f"dbt build failed with return code {return_code}"
        )

    log.info(f"dbt build finished in {elapsed:.1f}s")

    return {
        "script": "dbt build",
        "status": "success",
        "elapsed_seconds": round(elapsed, 1),
    }

@task(
    name="Run main schema backup step",
    retries=2,
    retry_delay_seconds=30,
)
def run_backup_task() -> dict:
    try:
        success = run_backup_step()
        if success:
            return {"stage": "main schema backup", "status": "success"}
        else:
            return {"stage": "main schema backup", "status": "failed"}
    except Exception as e:
        log.error(f"Main schema backup step failed. Error: {e}")
        return {"stage": "backup", "status": "failed", "error": str(e)}


@task(
    name="Sync data and logs to MinIO",
    retries=0,
)
def sync_minio_task() -> dict:
    log.info("Starting MinIO sync (data, logs, wts_logs)")
    try:
        # imported here so that a missing package or setting only fails this step, not the whole flow
        from shared.minio_sync import get_client, sync

        result = sync(get_client())
        for failure in result["failed"]:
            log.error(f"MinIO sync: {failure}")
        return {
            "stage": "minio_sync",
            "status": "failed" if result["failed"] else "success",
            "uploaded": result["uploaded"],
            "skipped": result["skipped"],
            "failed_files": len(result["failed"]),
        }
    except Exception as e:
        log.error(f"MinIO sync failed. Error: {e}")
        return {"stage": "minio_sync", "status": "failed", "error": str(e)}


def report_run(error: str = "") -> bool:
    """Add this run to Google Sheets and email its summary. Never raises.

    Returns True if Google Sheets now holds every local run."""
    from shared.run_report import parse_run

    in_sheets = False
    try:
        from shared.sheets_report import is_configured, push_runs

        if is_configured():
            log.info(f"Google Sheets rows added: {push_runs()}")
            in_sheets = True
        else:
            log.warning("Google Sheets is not set up in .env, skipping")
    except Exception as e:
        log.error(f"Google Sheets report failed. Error: {e}")

    try:
        from shared.email_report import send_email

        if send_email(parse_run(get_run_log_dir("orchestration").parent), error):
            log.info("Report email sent")
        else:
            log.warning("Email is not set up in .env, skipping")
    except Exception as e:
        log.error(f"Report email failed. Error: {e}")
    return in_sheets


def prune_local_logs() -> None:
    """Delete local logs older than 30 days. Never raises, never touches MinIO."""
    try:
        from shared.minio_sync import get_client, prune_logs

        log.info(f"Local logs older than 30 days: {prune_logs(get_client())}")
    except Exception as e:
        log.error(f"Deleting old local logs failed. Error: {e}")


@task(
    name="Run chunking and insert",
    retries=0,
)
def run_chunking_and_insert_task() -> dict:
    log.info("Starting chunking and insert (incremental job -> rag.vector_table)")
    try:
        result = chunking_and_insert()
        log.info(
            f"Chunking and insert finished. "
            f"Total jobs: {result['total_jobs']}, "
            f"total chunks: {result['total_chunks']}, "
            f"jobs with multiple chunks: {result['jobs_with_multiple_chunks']}"
        )
        return {"stage": "chunking_and_insert", "status": "success", **result}
    except Exception as e:
        log.error(f"Chunking and insert failed. Error: {e}")
        return {"stage": "chunking_and_insert", "status": "failed", "error": str(e)}
 
 
@task(
    name="Run backfill embeddings",
    retries=3,
)
def run_backfill_embeddings_task() -> dict:
    log.info("Starting backfill embeddings (Gemini gemini-embedding-001 -> rag.vector_table)")
    try:
        result = backfill_embeddings()
        log.info(f"Backfill embeddings finished. Total rows embedded: {result['total_embedded']}")
        return {"stage": "backfill_embeddings", "status": "success", **result}
    except Exception as e:
        log.error(f"Backfill embeddings failed. Error: {e}")
        return {"stage": "backfill_embeddings", "status": "failed", "error": str(e)}



# Number of seconds Windows waits before shutting down
SHUTDOWN_DELAY_SECONDS = 60

# Number of seconds to wait for user confirmation before proceeding with shutdown
CONFIRM_TIMEOUT_SECONDS = 30

# Set to False when testing the flow to prevent automatic shutdown
AUTO_SHUTDOWN = True

@task(
    name="Shutdown computer",
    retries=0,
)
def shutdown_computer() -> dict:
    """Schedule a Windows shutdown after the main flow finishes."""

    # Allow automatic shutdown to be disabled without removing this task
    if not AUTO_SHUTDOWN:
        log.info("Automatic shutdown is disabled")

        return {
            "stage": "shutdown",
            "status": "skipped",
        }

    # Ask the user to confirm shutdown; auto-confirm if no response within the timeout
    IDNO = 7
    MB_YESNO = 0x04
    MB_ICONQUESTION = 0x20
    MB_TOPMOST = 0x40000
    MB_SETFOREGROUND = 0x10000

    confirm_result = ctypes.windll.user32.MessageBoxTimeoutW(
        0,
        "Data job market flow has completed.\n"
        f"Your laptop will shut down automatically after {SHUTDOWN_DELAY_SECONDS}s if received no response.\n\n"
        "Do you want to shutdown the laptop",
        "Confirm",
        MB_YESNO | MB_ICONQUESTION | MB_TOPMOST | MB_SETFOREGROUND,
        0,
        CONFIRM_TIMEOUT_SECONDS * 1000,
    )

    if confirm_result == IDNO:
        log.info("User declined shutdown - cancelling")

        return {
            "stage": "shutdown",
            "status": "cancelled_by_user",
        }

    # /s: shut down the computer
    # /t: wait for the specified number of seconds
    # /f: force running applications to close
    # /c: display a shutdown reason/message
    command = [
        "shutdown.exe",
        "/s",
        "/t",
        str(SHUTDOWN_DELAY_SECONDS),
        "/f",
        "/c",
        "Data job market flow completed",
    ]

    # Schedule the shutdown and capture any error returned by Windows
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )

    # Raise an error if Windows fails to schedule the shutdown
    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to schedule shutdown: {result.stderr.strip()}"
        )

    log.info(
        f"Computer will shut down in {SHUTDOWN_DELAY_SECONDS} seconds"
    )

    return {
        "stage": "shutdown",
        "status": "scheduled",
        "delay_seconds": SHUTDOWN_DELAY_SECONDS,
    }



@flow(
    name="data-job-market-main-orchestrator",
    log_prints=True,
    task_runner=ThreadPoolTaskRunner(max_workers=MAX_PARALLEL_SCRIPTS),
)
def main_orchestrator() -> list[dict]:

    log.info("ENTERED MAIN ORCHESTRATOR")

    log.info("Starting main orchestrator")
    log.info(f"Root dir: {ROOT_DIR}")
    log.info(f"Scripts dir: {CRAWL_SCRIPT_DIR}")
    log.info(f"Max parallel scripts: {MAX_PARALLEL_SCRIPTS}")

    crawl_futures = {}

    for crawl_script_name in CRAWL_SCRIPTS:
        log.info(f"Submitting: {crawl_script_name}")
        crawl_futures[crawl_script_name] = run_crawler_scripts.submit(crawl_script_name) # .submit to run multiple scripts in parrallel

    '''
    example of crawl_futures:
    {
    "careerviet_nodriver.py": <PrefectFuture at 0x1a2b3c, state=Running>,
    "facebook_nodriver.py": <PrefectFuture at 0x4d5e6f, state=Running>,
    "itviec_nodriver.py": <PrefectFuture at 0x7g8h9i, state=Running>,
    "topcv_nodriver.py": <PrefectFuture at 0x1j2k3l, state=Running>,
    "vietnamworks_api.py": <PrefectFuture at 0x9m8n7p, state=Running>
    }
    '''
    
    
    crawl_results = [] # stores returned dict in run_crawler_scripts

    for crawl_script_name, future in crawl_futures.items(): # future stores the running state of a sub-process
        try:
            result = future.result() # future.result() gets the returned dict in run_crawler_scripts once it finishes running
            # .result() could throw an error from the associated task so this should be wrapped in a try-except block
            crawl_results.append(result)

        except Exception as e:
            log.error(f"Script failed: {crawl_script_name}. Error: {e}")

            crawl_results.append(
                {
                    "script": crawl_script_name,
                    "status": "failed",
                    "error": str(e),
                }
            )

    crawl_success_count = sum(1 for r in crawl_results if r["status"] == "success")
    crawl_failed_count = sum(1 for r in crawl_results if r["status"] == "failed")
    crawl_timeout_count = sum(1 for r in crawl_results if r["status"] == "timeout")

    log.info(
        f"Crawling finished"
        f". Success: {crawl_success_count}, Failed: {crawl_failed_count}, Timeout: {crawl_timeout_count}"
    )
    
    for result in crawl_results:
        log.info(f"Crawling's explicit result: {result}")
    
    
    # process
    process_futures = {}

    for process_script_name in PROCESS_SCRIPTS:
        log.info(f"Submitting: {process_script_name}")
        process_futures[process_script_name] = run_process_scripts.submit(process_script_name) # .submit to run multiple scripts in parrallel

    process_results = []

    for process_script_name, future in process_futures.items():
        try:
            result = future.result()
            process_results.append(result)

        except Exception as e:
            log.error(f"Script failed: {process_script_name}. Error: {e}")

            process_results.append(
                {
                    "script": process_script_name,
                    "status": "failed",
                    "error": str(e),
                }
            )

    process_success_count = sum(1 for r in process_results if r["status"] == "success")
    process_failed_count = sum(1 for r in process_results if r["status"] == "failed")
    process_timeout_count = sum(1 for r in process_results if r["status"] == "timeout")

    log.info(
        f"Process finished"
        f". Success: {process_success_count}, Failed: {process_failed_count}, Timeout: {process_timeout_count}"
    )
    
    for result in process_results:
        log.info(f"Process' explicit result: {result}")

    # kaggle orchestration starts
    log.info("Starting Kaggle pipeline (upload dataset -> push kernel -> poll status -> pull output)")

    kaggle_results = []

    try:
        dataset_slug = upload_dataset_task.submit().result()
        kernel_slug = push_kernel_task.submit(dataset_slug).result()
        poll_status_task.submit(kernel_slug).result()
        output_dir = pull_output_task.submit(kernel_slug).result()

        log.info(f"Kaggle pipeline finished. Output directory: {output_dir}")

        kaggle_results.append(
            {
                "stage": "kaggle_pipeline",
                "status": "success",
                "dataset": dataset_slug,
                "kernel": kernel_slug,
                "output_dir": str(output_dir),
            }
        )

    except Exception as e:
        log.error(f"Kaggle pipeline failed. Error: {e}")

        kaggle_results.append(
            {
                "stage": "kaggle_pipeline",
                "status": "failed",
                "error": str(e),
            }
        )

    for result in kaggle_results:
        log.info(f"Kaggle pipeline's explicit result: {result}")



    # finalize + uni_processor + staging load — only runs if all Kaggle tasks succeed
    kaggle_success = all(r["status"] == "success" for r in kaggle_results)

    if kaggle_success:
        finalize_result = run_finalize_task.submit().result()
        staging_result = run_staging_task.submit().result()
    else:
        log.warning("Skipping finalize: Kaggle pipeline did not succeed")
        log.warning("Skipping staging load: Kaggle pipeline did not succeed")
        finalize_result = {"stage": "finalize", "status": "skipped", "reason": "kaggle_pipeline not successful"}
        staging_result = {"stage": "staging", "status": "skipped", "reason": "kaggle_pipeline not successful"}
        
    log.info(f"Finalize's explicit result: {finalize_result}")
    log.info(f"Staging's explicit result: {staging_result}")
    


    # dbt build — only runs if staging load succeeds
    log.info("Starting dbt build")
    dbt_results = []

    if staging_result["status"] == "success":
        try:
            dbt_result = run_dbt_build.submit().result()
            dbt_results.append(dbt_result)

        except Exception as e:
            log.error(f"dbt build failed. Error: {e}")

            dbt_results.append(
                {
                    "script": "dbt build",
                    "status": "failed",
                    "error": str(e),
                }
            )
    else:
        log.warning("Skipping dbt build: staging load did not succeed")
        dbt_results.append(
            {
                "script": "dbt build",
                "status": "skipped",
                "reason": "staging load not successful",
            }
        )

    log.info(f"dbt build's explicit result: {dbt_results[0]}")


    # backup step — only runs if dbt build succeeds
    log.info("Starting backup step")
    backup_results = []
    if dbt_results[0]["status"] == "success":
        backup_result = run_backup_task.submit().result()
        backup_results.append(backup_result)
    else:
        log.warning("Skipping backup step: dbt build did not succeed")
        backup_results.append(
            {
                "stage": "backup",
                "status": "skipped",
                "reason": "dbt build not successful",
            }
        )

    log.info(f"Backup's explicit result: {backup_results[0]}")
    
    
    log.info("Starting vector pipeline (chunking_and_insert -> backfill_embeddings)")
 
    vector_pipeline_results = []
    
    chunking_result = run_chunking_and_insert_task()
    vector_pipeline_results.append(chunking_result)
    
    if chunking_result["status"] == "success":
        embedding_result = run_backfill_embeddings_task()
    else:
        log.error(
            "Skipping backfill_embeddings because chunking_and_insert failed: "
            f"{chunking_result.get('error')}"
        )
        embedding_result = {
            "stage": "backfill_embeddings",
            "status": "skipped",
            "reason": "chunking_and_insert failed",
        }
    vector_pipeline_results.append(embedding_result)
    
    vector_success_count = sum(1 for r in vector_pipeline_results if r["status"] == "success")
    vector_failed_count = sum(1 for r in vector_pipeline_results if r["status"] == "failed")
    vector_skipped_count = sum(1 for r in vector_pipeline_results if r["status"] == "skipped")
    
    log.info(
        f"Vector pipeline finished"
        f". Success: {vector_success_count}, Failed: {vector_failed_count}, Skipped: {vector_skipped_count}"
    )
    
    for result in vector_pipeline_results:
        log.info(f"Vector pipeline result: {result}")

    # Last stage before shutdown, so this run's logs are uploaded too.
    # The few log lines written after this point are uploaded by the next run.
    minio_result = sync_minio_task.submit().result()
    log.info(f"MinIO sync's explicit result: {minio_result}")

    in_sheets = report_run()

    # Old logs may only go once MinIO has the files and Google Sheets has their numbers
    if minio_result["status"] == "success" and in_sheets:
        prune_local_logs()
    else:
        log.warning("Old local logs kept: MinIO or Google Sheets is not up to date")

    # Schedule computer shutdown only after every stage in the flow has finished
    shutdown_result = shutdown_computer.submit().result()

    # Record whether shutdown was scheduled or skipped
    log.info(f"Shutdown's explicit result: {shutdown_result}")


if __name__ == "__main__":
    try:
        main_orchestrator()
    except BaseException as e:  # also Ctrl+C
        log.error(f"The flow stopped. Error: {type(e).__name__}: {e}")
        report_run(error=f"{type(e).__name__}: {e}")
        raise