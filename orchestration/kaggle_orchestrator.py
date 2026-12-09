from __future__ import annotations

import json
import os
from dotenv import load_dotenv
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from prefect import task

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.log_utils import setup_orchestration_log


# config
load_dotenv()
KAGGLE_USERNAME = os.getenv("KAGGLE_USERNAME")
DATASET_SLUG = f"{KAGGLE_USERNAME}/to-process"

REPO_ROOT = Path(__file__).resolve().parent.parent

KAGGLE_TO_PROCESS_DIR = REPO_ROOT / "kaggle_to_process"
KAGGLE_STAGING_DIR = REPO_ROOT / "kaggle_staging"
DOWNLOAD_ROOT = REPO_ROOT / "kaggle_results"

SHARED_SRC = REPO_ROOT / "shared"

KERNEL_DIR = REPO_ROOT / "kaggle"
KERNEL_METADATA_PATH = KERNEL_DIR / "kernel-metadata.json"

WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS = 10

DATASET_UPLOAD_ACCEPTED_MARKERS = (
    "Dataset version is being created",
    "Dataset version created",
    "Dataset is being created",
    "Dataset created",
)

# after the upload, wait until Kaggle has finished processing the new dataset
# version before pushing the kernel; otherwise the kernel sits in "queued"
DATASET_READY_POLL_INTERVAL_SECONDS = 15
DATASET_READY_TIMEOUT_SECONDS = 60 * 30

POLL_INTERVAL_SECONDS = 30
POLL_TIMEOUT_SECONDS = 60 * 60 * 5 # maximum 5 hours allowed for processing step


log = setup_orchestration_log()

env = os.environ.copy()
env["PYTHONUTF8"] = "1"
env["PYTHONIOENCODING"] = "utf-8"

# kaggle/api helper functions

def get_kaggle_api():
    """Return authenticated Kaggle API for kernel push/status/output steps."""
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    return api


def get_kaggle_executable() -> str:
    """Prefer kaggle.exe from the active virtual environment."""
    
    kaggle_exe = Path(sys.executable).with_name("kaggle.exe")
    # sys.executable returns the cwd of the current Python script
    # .with_name("kaggle.exe") substitues python.exe with kaggle.exe

    if kaggle_exe.exists():
        return str(kaggle_exe)
    return "kaggle"


def stop_process_tree(process: subprocess.Popen) -> None:
    """Stop a process and its children."""
    if process.poll() is not None:
        return

    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return


def read_stdout_chars(stdout, output_queue: queue.Queue[str]) -> None:
    """Read stdout one character at a time so Kaggle progress-bar output cannot block by line."""
    try:
        while True:
            char = stdout.read(1)

            if char == "": # end of file
                break

            output_queue.put(char)
    finally:
        output_queue.put("__EOF__") # put __EOF__ at the end of file if there is no more data from stdout


def run_kaggle_upload_until_accepted(command: list[str]) -> None:
    """
    Run `kaggle datasets version`.
clear
    Once Kaggle prints "Dataset version is being created", the upload has been
    accepted by Kaggle. Then:
    - wait 10 seconds
    - stop only the local Kaggle CLI process if it is still alive
    - continue to the kernel step

    No dataset version confirmation/check is performed.
    """
    command_text = " ".join(command)

    log.info("Running Kaggle Dataset upload command: %s", command_text)
    log.info("[kaggle_tasks] DATASET UPLOAD STEP")
    log.info("[kaggle_tasks] Command: %s", command_text)

    creationflags = 0
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL, # wont wait for user input, DEVNULL discards process input/output
        stdout=subprocess.PIPE, # pipe output to another place
        stderr=subprocess.STDOUT, # merge error logging to normal logging
        text=True, # force Python to return output in text type instead of binary type
        encoding="utf-8",
        errors="replace", # replace error character with "?"
        bufsize=0, # not allow buffing so that logging can appear in the local right away
        creationflags=creationflags, # create a process group for kaggle tasks
        env=env,
    )

    assert process.stdout is not None

    output_queue: queue.Queue[str] = queue.Queue() # save data from stdout
    
    # a thread processes task sequentially
    thread = threading.Thread(
        target=read_stdout_chars,
        args=(process.stdout, output_queue),
        daemon=True,
    )
    
    thread.start()

    output_buffer = ""

    # continuously get output from Kaggle and process
    while True:
        try:
            char = output_queue.get(timeout=0.1)
            
        except queue.Empty: # if there is no new data in stdout
            if process.poll() is not None and not thread.is_alive(): # check if the process has stopped
                # process.poll() is None means its still running
                # thread.is_alive() = still reading output from kaggle cli
                return_code = process.wait(timeout=5)

                if return_code != 0: # fail
                    raise RuntimeError(
                        f"Kaggle dataset upload failed with exit code {return_code}: "
                        f"{command_text}\nLast output:\n{output_buffer[-2000:]}"
                    )

                log.info("Kaggle Dataset upload command exited successfully.")
                log.info("[kaggle_tasks] Full command output:\n%s", output_buffer)
                log.info(
                    "[kaggle_tasks] Upload command exited. Waiting %ss before pushing kernel.",
                    WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS,
                )
                time.sleep(WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS)
                return

            continue

        if char == "__EOF__":
            return_code = process.wait(timeout=5)

            if return_code != 0:
                raise RuntimeError(
                    f"Kaggle dataset upload failed with exit code {return_code}: "
                    f"{command_text}\nLast output:\n{output_buffer[-2000:]}"
                )

            log.info("Kaggle Dataset upload command exited successfully.")
            log.info("[kaggle_tasks] Full command output:\n%s", output_buffer)
            log.info(
                "[kaggle_tasks] Upload command exited. Waiting %ss before pushing kernel.",
                WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS,
            )
            time.sleep(WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS)
            return

        print(char, end="", flush=True) 
        output_buffer += char

        if len(output_buffer) > 5000:
            output_buffer = output_buffer[-5000:]

        if any(marker in output_buffer for marker in DATASET_UPLOAD_ACCEPTED_MARKERS):
            log.info(
                "[kaggle_tasks] Upload accepted by Kaggle. Waiting %ss before pushing kernel.",
                WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS,
            )
            log.info("[kaggle_tasks] Output so far:\n%s", output_buffer)

            time.sleep(WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS)

            if process.poll() is None:
                log.info("[kaggle_tasks] Stopping local Kaggle CLI process and continuing.")
                stop_process_tree(process)

            return

def run_kaggle_cli(command: list[str], label: str, max_retries: int = 3, backoff_seconds: int = 15) -> str:
    """Run a kaggle CLI command to completion and return combined stdout/stderr."""
    log.info("Running: %s", " ".join(command))

    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
                env=env,
            )
            log.info("[%s] output:\n%s", label, result.stdout)

            if result.returncode != 0:
                raise RuntimeError(f"{label} failed (exit {result.returncode}):\n{result.stdout[-2000:]}")

            return result.stdout

        # guard against https error
        except Exception as e:
            last_error = e
            if attempt < max_retries:
                log.warning(
                    f"[{label}] attempt {attempt}/{max_retries} failed: {e}. "
                    f"Retrying in {backoff_seconds}s..."
                )
                time.sleep(backoff_seconds)
            else:
                log.error(f"[{label}] failed after {max_retries} attempts.")

    raise last_error


# file and folder helper functions

def require_path_exists(path: Path, label: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"{label} does not exist: {path}")


def require_dir_has_files(path: Path, label: str) -> None:
    require_path_exists(path, label)

    has_file = any(item.is_file() for item in path.rglob("*"))

    if not has_file:
        raise FileNotFoundError(f"{label} exists but contains no files: {path}")


def clean_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)

    path.mkdir(parents=True, exist_ok=True)


def copy_source_to_staging() -> None:
    """Build the Kaggle Dataset upload folder."""
    require_dir_has_files(KAGGLE_TO_PROCESS_DIR, "Kaggle input directory")
    require_path_exists(SHARED_SRC, "Shared source directory")

    clean_dir(KAGGLE_STAGING_DIR)

    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
    )

    destination_dir = KAGGLE_STAGING_DIR / "kaggle_to_process"
    shutil.copytree(
        KAGGLE_TO_PROCESS_DIR,
        destination_dir,
        ignore=ignore,
    )

    local_utils_dir = KAGGLE_STAGING_DIR / "local_utils"

    shutil.copytree(
        SHARED_SRC,
        local_utils_dir / "shared",
        ignore=ignore,
    )

    log.info("Copied input data from %s.", KAGGLE_TO_PROCESS_DIR)
    log.info("Built local_utils from %s and %s.", SHARED_SRC)


def write_dataset_metadata() -> None:
    """Write dataset-metadata.json required by Kaggle CLI."""
    metadata = {
        "title": DATASET_SLUG.split("/")[-1],
        "id": DATASET_SLUG,
        "licenses": [
            {
                "name": "CC0-1.0",
            }
        ],
    }

    metadata_path = KAGGLE_STAGING_DIR / "dataset-metadata.json"

    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    log.info("Wrote dataset metadata to %s.", metadata_path)


def clear_kaggle_to_process_dir() -> None:
    clean_dir(KAGGLE_TO_PROCESS_DIR)
    log.info("Cleared %s for the next run.", KAGGLE_TO_PROCESS_DIR)


# kernel metadata helper functions

def read_kernel_metadata() -> dict[str, Any]:
    require_path_exists(KERNEL_METADATA_PATH, "Kernel metadata file")

    return json.loads(KERNEL_METADATA_PATH.read_text(encoding="utf-8"))


def write_kernel_metadata(metadata: dict[str, Any]) -> None:
    KERNEL_METADATA_PATH.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def sync_kernel_dataset_source(dataset_slug: str) -> str:
    """
    Make sure kaggle/kernel-metadata.json references only the current dataset.

    This pipeline uses exactly one upstream dataset at a time, so
    dataset_sources is fully replaced (not appended to) with [dataset_slug].
    This prevents stale/renamed dataset slugs from lingering and being
    mounted alongside the current one.

    Return the kernel slug from metadata["id"].
    """
    kernel_metadata = read_kernel_metadata()

    kernel_slug = kernel_metadata.get("id")

    if not kernel_slug:
        raise ValueError(
            f"Missing 'id' in {KERNEL_METADATA_PATH}. "
            "Set it to something like '<username>/your-kernel-name'."
        )

    dataset_sources = kernel_metadata.get("dataset_sources") or []

    if dataset_sources != [dataset_slug]:
        kernel_metadata["dataset_sources"] = [dataset_slug]
        write_kernel_metadata(kernel_metadata)
        log.info("Set kernel metadata dataset source to %s.", dataset_slug)
    else:
        log.info("Kernel metadata already references dataset source %s.", dataset_slug)

    return kernel_slug


def get_kernel_status_value(response: Any) -> str | None:
    if isinstance(response, dict):
        return response.get("status")

    return getattr(response, "status", None)


# define prefect tasks 

def dataset_exists(dataset_slug: str) -> bool:
    """
    Check whether the Kaggle dataset already exists.

    Uses `datasets files <slug>` as an existence probe: it succeeds (exit 0)
    if the dataset exists, and fails (non-zero exit / 404) if it doesn't.
    """
    result = subprocess.run(
        [get_kaggle_executable(), "datasets", "files", dataset_slug], 
        # kaggle datasets files <dataset_slug> returns a list of files in the data
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=env,
    )
    return result.returncode == 0


def get_dataset_state(dataset_slug: str) -> tuple[str, int | None]:
    """Return (processing status, current version number) of a Kaggle dataset.

    Status is lowercase, e.g. "ready", "blobs_received", "failed".
    """
    payload = json.loads(get_kaggle_api().dataset_status(dataset_slug, format="json"))
    return payload["status"], payload.get("current_version_number")


def wait_for_dataset_ready(dataset_slug: str, previous_version: int | None) -> None:
    """
    Block until Kaggle has finished processing the uploaded dataset version.

    If previous_version is given, also wait until the current version number
    is above it, so a "ready" status left over from the old version is not
    mistaken for the new one.
    """
    elapsed = 0

    while elapsed < DATASET_READY_TIMEOUT_SECONDS:
        try:
            status, version = get_dataset_state(dataset_slug)
        except Exception as e:  # a just-created dataset can 404 briefly
            log.warning("[kaggle_tasks] Could not read status of %s: %s", dataset_slug, e)
        else:
            log.info(
                "[kaggle_tasks] Dataset %s status=%s version=%s (waiting for a version above %s).",
                dataset_slug, status, version, previous_version,
            )

            if status in ("failed", "deleted"):
                raise RuntimeError(f"Kaggle dataset {dataset_slug} processing ended with status '{status}'.")

            is_new_version = previous_version is None or (version is not None and version > previous_version)
            if status == "ready" and is_new_version:
                log.info("[kaggle_tasks] Dataset %s version %s is ready.", dataset_slug, version)
                return

        time.sleep(DATASET_READY_POLL_INTERVAL_SECONDS)
        elapsed += DATASET_READY_POLL_INTERVAL_SECONDS

    raise TimeoutError(
        f"Kaggle dataset {dataset_slug} was not ready within {DATASET_READY_TIMEOUT_SECONDS}s."
    )


@task(name="upload_dataset")
def upload_dataset_task() -> str:
    """
    Stage local files and upload them to the Kaggle Dataset.

    If the dataset already exists, push a new version (`datasets version`).
    If it does not exist (e.g. it was deleted), create it from scratch
    (`datasets create`).

    After Kaggle accepts the upload, wait until the new dataset version is
    processed ("ready") so the kernel pushed next does not sit in the queue.
    """
    copy_source_to_staging()
    write_dataset_metadata()

    previous_version = None

    if dataset_exists(DATASET_SLUG):
        try:
            _, previous_version = get_dataset_state(DATASET_SLUG)
        except Exception as e:
            log.warning("[kaggle_tasks] Could not read current version of %s: %s", DATASET_SLUG, e)

        log.info("Dataset %s exists (version %s). Creating a new version...", DATASET_SLUG, previous_version)
        command = [
            get_kaggle_executable(),
            "datasets",
            "version", # create a new version for an existing dataset
            "-p", # -p = --path
            str(KAGGLE_STAGING_DIR),
            "-m",
            "Automated nightly data upload",
            "--dir-mode",
            "zip", # zip the to-be-uploaded dir before pushing
        ]
    else:
        log.info("Dataset %s does not exist. Creating it...", DATASET_SLUG)
        command = [
            get_kaggle_executable(),
            "datasets",
            "create",
            "-p",
            str(KAGGLE_STAGING_DIR),
            "--dir-mode",
            "zip",
        ]

    run_kaggle_upload_until_accepted(command)
    wait_for_dataset_ready(DATASET_SLUG, previous_version)

    log.info("Dataset upload step finished for %s.", DATASET_SLUG)

    clear_kaggle_to_process_dir()

    return DATASET_SLUG


@task(name="push_kernel")
def push_kernel_task(dataset_slug: str) -> str:
    """Push and run the Kaggle kernel after ensuring metadata references the dataset."""
    require_path_exists(KERNEL_DIR, "Kernel directory")
    require_path_exists(KERNEL_METADATA_PATH, "Kernel metadata file")

    kernel_slug = sync_kernel_dataset_source(dataset_slug)

    log.info("Pushing Kaggle kernel from %s...", KERNEL_DIR)
    run_kaggle_cli(
        [get_kaggle_executable(), "kernels", "push", "-p", str(KERNEL_DIR)],
        "Kernel push",
    )

    log.info("Pushed Kaggle kernel: %s", kernel_slug)

    return kernel_slug


def parse_kernel_status_from_cli(output: str) -> str:
    """Parse the status keyword out of `kaggle kernels status` CLI text output.

    Kaggle CLI prints e.g.: has status "KernelWorkerStatus.RUNNING"
    or sometimes just: has status "complete"
    """
    match = re.search(r'has status "([\w.]+)"', output)

    if not match:
        return "unknown"

    raw_status = match.group(1)
    # "KernelWorkerStatus.RUNNING" -> "running"; "complete" -> "complete"
    return raw_status.split(".")[-1].lower()

# poll = continuously check
@task(name="poll_kernel_status", retries=0)
def poll_status_task(kernel_slug: str) -> str:
    """Poll the Kaggle kernel until it completes, errors, gets cancelled, or times out."""
    elapsed = 0

    while elapsed < POLL_TIMEOUT_SECONDS:
        output = run_kaggle_cli(
            [get_kaggle_executable(), "kernels", "status", kernel_slug],
            "Kernel status check",
        )
        status = parse_kernel_status_from_cli(output)

        log.info("Kernel status: %s | elapsed=%ss", status, elapsed)

        if status == "complete":
            log.info("Kaggle kernel completed successfully: %s", kernel_slug)
            return status

        if "error" in status or "cancel" in status:
            raise RuntimeError(
                f"Kaggle kernel finished with status '{status}', not 'complete'. "
                f"Kernel: {kernel_slug}. Check the logs at "
                f"https://www.kaggle.com/code/{kernel_slug} for details."
            )

        time.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS

    raise TimeoutError(
        f"Kaggle kernel did not complete within {POLL_TIMEOUT_SECONDS}s. "
        f"Kernel: {kernel_slug}"
    )


@task(name="pull_output")
def pull_output_task(kernel_slug: str) -> Path:
    """Download the Kaggle kernel output to local kaggle_results/."""
    clean_dir(DOWNLOAD_ROOT)

    log.info("Pulling Kaggle kernel output for %s...", kernel_slug)
    run_kaggle_cli(
        [get_kaggle_executable(), "kernels", "output", kernel_slug, "-p", str(DOWNLOAD_ROOT)],
        "Kernel output pull",
    )

    log.info("Pulled Kaggle kernel output to %s.", DOWNLOAD_ROOT)

    return DOWNLOAD_ROOT


# manual runner - used for testing
def run_kaggle_tasks_once() -> Path:
    """
    Run all tasks once without requiring a Prefect flow.

    Useful for local testing:
        python orchestration/kaggle_tasks.py
    """
    dataset_slug = upload_dataset_task.fn() # .fn() runs a Python function defined as a Prefect like a normal function
    kernel_slug = push_kernel_task.fn(dataset_slug)
    poll_status_task.fn(kernel_slug)
    output_dir = pull_output_task.fn(kernel_slug)

    return output_dir


if __name__ == "__main__":
    result_dir = run_kaggle_tasks_once()
    log.info("Kaggle tasks finished. Output directory: %s", result_dir)