from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from shared.log_utils import setup_orchestration_log

from prefect import flow, task
from prefect.task_runners import ThreadPoolTaskRunner # decides how tasks should run (consequently, in parrallel, etc.)

log = setup_orchestration_log()


ROOT_DIR = Path(r"F:\data_job_market_repo")

MAX_PARALLEL_SCRIPTS = 6
SCRIPT_TIMEOUT_SECONDS = 6 * 60 * 60
STOP_ON_FAILURE = False



def kill_process_tree(pid: int) -> None:
    '''terminate a sub-process (a crawling script - the process is this orchestrator script) and its entire process tree - used to terminate crawling scripts if they reach their timeout '''
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(pid)], # /F = forced kill, /T - kill process tree
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, # hide outputs and errors of taskkill command
        check=False, # don't raise error if taskkill fails
    )

CRAWL_SCRIPTS_DIR = ROOT_DIR / "nodriver_scripts"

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
    timeout_seconds=SCRIPT_TIMEOUT_SECONDS + 300, # 300s extra time is for the sub-processes to be thoroughly killed and cleaned
)
def run_crawler_script(crawl_script_name: str) -> dict:

    script_path = CRAWL_SCRIPTS_DIR / crawl_script_name

    if not script_path.exists():
        raise FileNotFoundError(f"Script not found: {script_path}")

    env = os.environ.copy() # copy environment variables for the child script
    env["PYTHONUNBUFFERED"] = "1" # force a sub script to stream their log in real-time

    command = [sys.executable, str(script_path)] # make sure the script in script_path is executed by the right interpreter

    log.info(f"Starting script: {crawl_script_name}")
    log.info(f"Command: {' '.join(command)}")
    log.info(f"CWD: {ROOT_DIR}")

    log.info(f"\n========== START {crawl_script_name} ==========", flush=True) # flush=True forces the script to stream their log in real-time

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
        return_code = process.wait(timeout=SCRIPT_TIMEOUT_SECONDS) # wait for 6 crawling scripts to finish their run before returning exit code, would return exit code right after make a process run if not waits

    # prevent the script from running for more than SCRIPT_TIMEOUT_SECONDS
    except subprocess.TimeoutExpired:
        elapsed = time.time() - start_time

        log.error(
            f"Timeout: {crawl_script_name} exceeded "
            f"{SCRIPT_TIMEOUT_SECONDS / 60:.0f} minutes. Killing process tree..."
        )

        kill_process_tree(process.pid)

        return {
            "script": crawl_script_name,
            "status": "success",
            "message": "Reached maximum allowed runtime, terminated by the user",
            "elapsed_seconds": round(elapsed, 1),
        }

    elapsed = time.time() - start_time

    log.info(f"========== END {crawl_script_name} ==========\n", flush=True)

    if return_code != 0:
        raise RuntimeError(
            f"{crawl_script_name} failed with return code {return_code}"
            f"Elapsed: {elapsed:.1f}s"
        )

    log.info(f"Finished script: {crawl_script_name} in {elapsed:.1f}s")

    return {
        "script": crawl_script_name,
        "status": "success",
        "elapsed_seconds": round(elapsed, 1),
    }


PROCESS_SCRIPT_DIR = ROOT_DIR / "processors"

PROCESS_SCRIPTS = [
    "careerviet_nodriver.py",
    "facebook_nodriver.py",
    "itviec_nodriver.py",
    "linkedin_nodriver.py",
    "topcv_nodriver.py",
    "vnw_api.py",
]

@task(
    name="Run process scripts",
    retries=0
)
def run_process_scripts(process_script_name: str) -> dict:
    # script_path = CRAWL_SCRIPTS_DIR / process_script_name

    # if not script_path.exists():
    #     raise FileNotFoundError(f"Script not found: {script_path}")

    # env = os.environ.copy() # copy environment variables for the child script
    # env["PYTHONUNBUFFERED"] = "1" # force a sub script to stream their log in real-time

    # command = [sys.executable, str(script_path)] # make sure the script in script_path is executed by the right interpreter

    # log.info(f"Starting script: {process_script_name}")
    # log.info(f"Command: {' '.join(command)}")
    # log.info(f"CWD: {ROOT_DIR}")

    # log.info(f"\n========== START {process_script_name} ==========", flush=True) # flush=True forces the script to stream their log in real-time

    # start_time = time.time()

    # creationflags = subprocess.CREATE_NEW_PROCESS_GROUP # gather a process and its sub-processes to form a group so that kill_process_tree can work better

    # # Popen used to run other Python scripts, terminal commands, or independent child processes
    # process = subprocess.Popen(
    #     command,
    #     cwd=str(ROOT_DIR),
    #     env=env,
    #     text=True,
    #     creationflags=creationflags,
    # )

    # try:
    #     return_code = process.wait(timeout=SCRIPT_TIMEOUT_SECONDS) # wait for 6 crawling scripts to finish their run before returning exit code, would return exit code right after make a process run if not waits

    # # prevent the script from running for more than SCRIPT_TIMEOUT_SECONDS
    # except subprocess.TimeoutExpired:
    #     elapsed = time.time() - start_time

    #     log.error(
    #         f"Timeout: {process_script_name} exceeded "
    #         f"{SCRIPT_TIMEOUT_SECONDS / 60:.0f} minutes. Killing process tree..."
    #     )

    #     kill_process_tree(process.pid)

    #     return {
    #         "script": process_script_name,
    #         "status": "success",
    #         "message": "Reached maximum allowed runtime, terminated by the user",
    #         "elapsed_seconds": round(elapsed, 1),
    #     }

    # elapsed = time.time() - start_time

    # log.info(f"========== END {process_script_name} ==========\n", flush=True)

    # if return_code != 0:
    #     raise RuntimeError(
    #         f"{process_script_name} failed with return code {return_code}"
    #         f"Elapsed: {elapsed:.1f}s"
    #     )

    # log.info(f"Finished script: {process_script_name} in {elapsed:.1f}s")

    # return {
    #     "script": process_script_name,
    #     "status": "success",
    #     "elapsed_seconds": round(elapsed, 1),
    # }
    pass


@flow(
    name="data-job-market-main-orchestrator",
    log_prints=True,
    task_runner=ThreadPoolTaskRunner(max_workers=MAX_PARALLEL_SCRIPTS),
    timeout_seconds=len(CRAWL_SCRIPTS) * (SCRIPT_TIMEOUT_SECONDS + 300), # each crawling script is given 6 hrs to run and 300s extra time to stop
)
def main_orchestrator() -> list[dict]:
    

    log.info("ENTERED MAIN ORCHESTRATOR", flush=True)

    log.info("Starting main orchestrator")
    log.info(f"Root dir: {ROOT_DIR}")
    log.info(f"Scripts dir: {CRAWL_SCRIPTS_DIR}")
    log.info(f"Max parallel scripts: {MAX_PARALLEL_SCRIPTS}")

    futures = {}

    for crawl_script_name in CRAWL_SCRIPTS:
        log.info(f"Submitting: {crawl_script_name}", flush=True)
        futures[crawl_script_name] = run_crawler_script.submit(crawl_script_name) # .submit to run multiple scripts in parrallel

    results = []

    for crawl_script_name, future in futures.items(): # future stores the running state of a sub-process
        try:
            result = future.result()
            results.append(result)

        except Exception as e:
            log.error(f"Script failed: {crawl_script_name}. Error: {e}")

            results.append(
                {
                    "script": crawl_script_name,
                    "status": "failed",
                    "error": str(e),
                }
            )

            if STOP_ON_FAILURE:
                raise

    success_count = sum(1 for r in results if r["status"] == "success")
    failed_count = sum(1 for r in results if r["status"] == "failed")

    log.info(
        f"Orchestrator finished. "
        f"Success: {success_count}, Failed: {failed_count}"
    )

    for result in results:
        log.info(result)

    return results


if __name__ == "__main__":
    main_orchestrator()