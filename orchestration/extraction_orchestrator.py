"""Extraction step of the pipeline: runs extraction/run_extraction.py on this machine.

It runs in its own process, so the model's VRAM is freed when it ends and a run
that hangs can be stopped at EXTRACTION_TIMEOUT_SECONDS.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from prefect import task

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.log_utils import setup_orchestration_log

REPO_ROOT = Path(__file__).resolve().parent.parent
EXTRACTION_SCRIPT = REPO_ROOT / "extraction" / "run_extraction.py"
EXTRACTION_TO_PROCESS_DIR = REPO_ROOT / "extraction_to_process"
EXTRACTION_RESULTS_DIR = REPO_ROOT / "extraction_results"

# one GPU and one prompt at a time: allow far longer than the old 5 hours on Kaggle
EXTRACTION_TIMEOUT_SECONDS = 60 * 60 * 8

log = setup_orchestration_log()


def stop_process_tree(process: subprocess.Popen) -> None:
    if process.poll() is None:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


@task(name="run_extraction", retries=0)
def run_extraction_task() -> dict:
    """Run the extraction script; raise if it fails or times out."""
    inputs = sorted(EXTRACTION_TO_PROCESS_DIR.glob("*.parquet"))
    if not inputs:
        log.info(f"No files in {EXTRACTION_TO_PROCESS_DIR}, nothing to extract")
        return {"stage": "extraction", "status": "success", "input_files": 0, "elapsed_seconds": 0}

    log.info(f"Extracting {len(inputs)} files: {', '.join(p.name for p in inputs)}")

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    started = time.time()
    process = subprocess.Popen(
        [sys.executable, str(EXTRACTION_SCRIPT)],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )

    timed_out = threading.Event()

    def on_timeout():
        timed_out.set()
        stop_process_tree(process)

    timer = threading.Timer(EXTRACTION_TIMEOUT_SECONDS, on_timeout)
    timer.start()

    # the script writes its own log files; its output is only echoed to the console here
    tail = []
    try:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            tail = (tail + [line])[-40:]
        return_code = process.wait()
    finally:
        timer.cancel()

    elapsed = round(time.time() - started, 1)
    if timed_out.is_set():
        raise TimeoutError(f"Extraction did not finish within {EXTRACTION_TIMEOUT_SECONDS}s")
    if return_code != 0:
        raise RuntimeError(f"Extraction exited with code {return_code}. Last output:\n{''.join(tail)[-2000:]}")

    results = len(list((EXTRACTION_RESULTS_DIR / "result_data").glob("*.parquet")))
    return {
        "stage": "extraction",
        "status": "success",
        "input_files": len(inputs),
        "result_files": results,
        "elapsed_seconds": elapsed,
    }


if __name__ == "__main__":
    log.info(f"Extraction result: {run_extraction_task.fn()}")
