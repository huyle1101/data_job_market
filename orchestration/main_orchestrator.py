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
SCRIPTS_DIR = ROOT_DIR / "nodriver_scripts"

MAX_PARALLEL_SCRIPTS = 6
SCRIPT_TIMEOUT_SECONDS = 6 * 60 * 60
STOP_ON_FAILURE = False

CRAWL_SCRIPTS = [
    "careerviet_nodriver.py",
    "facebook_nodriver.py",
    "itviec_nodriver.py",
    "linkedin_nodriver.py",
    "topcv_nodriver.py",
    "vnw_api.py",
]

def kill_process_tree(pid: int) -> None:
    '''terminate a process and its sub-processes - used to terminate crawling scripts if they reach their timeout '''
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(pid)], # /F = forced kill, /T - kill process tree
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, # hide outputs and errors of taskkill command
        check=False, # don't raise error if taskkill fails
    )


# define a task
@task(
    name="Run crawler script",
    retries=0,
    timeout_seconds=SCRIPT_TIMEOUT_SECONDS + 300,
)
def run_crawler_script(script_name: str) -> dict:

    script_path = SCRIPTS_DIR / script_name

    if not script_path.exists():
        raise FileNotFoundError(f"Script not found: {script_path}")

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"

    command = [sys.executable, str(script_path)]

    log.info(f"Starting script: {script_name}")
    log.info(f"Command: {' '.join(command)}")
    log.info(f"CWD: {ROOT_DIR}")

    log.info(f"\n========== START {script_name} ==========", flush=True)

    start_time = time.time()

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    preexec_fn = None

    process = subprocess.Popen(
        command,
        cwd=str(ROOT_DIR),
        env=env,
        text=True,
        creationflags=creationflags,
        preexec_fn=preexec_fn,
    )

    try:
        return_code = process.wait(timeout=SCRIPT_TIMEOUT_SECONDS)

    except subprocess.TimeoutExpired:
        elapsed = time.time() - start_time

        log.error(
            f"Timeout: {script_name} exceeded "
            f"{SCRIPT_TIMEOUT_SECONDS / 60:.0f} minutes. Killing process tree..."
        )

        kill_process_tree(process.pid)

        raise TimeoutError(
            f"{script_name} timed out after {elapsed:.1f}s"
        )

    elapsed = time.time() - start_time

    log.info(f"========== END {script_name} ==========\n", flush=True)

    if return_code != 0:
        raise RuntimeError(
            f"{script_name} failed with return code {return_code}. "
            f"Elapsed: {elapsed:.1f}s"
        )

    log.info(f"Finished script: {script_name} in {elapsed:.1f}s")

    return {
        "script": script_name,
        "status": "success",
        "elapsed_seconds": round(elapsed, 1),
    }


# =====================
# FLOW
# =====================

@flow(
    name="job-market-main-orchestrator",
    log_prints=True,
    task_runner=ThreadPoolTaskRunner(max_workers=MAX_PARALLEL_SCRIPTS),
    timeout_seconds=len(CRAWL_SCRIPTS) * (SCRIPT_TIMEOUT_SECONDS + 300),
)
def main_orchestrator() -> list[dict]:
    

    print("ENTERED MAIN ORCHESTRATOR", flush=True)

    log.info("Starting main orchestrator")
    log.info(f"Root dir: {ROOT_DIR}")
    log.info(f"Scripts dir: {SCRIPTS_DIR}")
    log.info(f"Max parallel scripts: {MAX_PARALLEL_SCRIPTS}")

    futures = {}

    for script_name in CRAWL_SCRIPTS:
        print(f"Submitting: {script_name}", flush=True)
        futures[script_name] = run_crawler_script.submit(script_name)

    results = []

    for script_name, future in futures.items():
        try:
            result = future.result()
            results.append(result)

        except Exception as e:
            log.error(f"Script failed: {script_name}. Error: {e}")

            results.append(
                {
                    "script": script_name,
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