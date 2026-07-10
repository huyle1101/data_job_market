"""
kaggle_tasks.py — Kaggle upload then push kernel
===============================================

Pipeline:
1. Stage local data + local utils into kaggle_staging/
2. Upload kaggle_staging/ to an existing Kaggle Dataset
3. As soon as Kaggle accepts the dataset version, wait 10 seconds
4. Push the Kaggle kernel
5. Poll kernel status until complete/error/timeout
6. Pull kernel output back to kaggle_results/

Important:
- This file still uploads the dataset.
- This file does NOT confirm/check dataset version after upload.
- This file does NOT call api.dataset_create_version().
- This file does NOT call api.dataset_create_new().
"""

from __future__ import annotations

import json
import os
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


# =============================================================================
# Config
# =============================================================================

DATASET_SLUG = "quanghuylt/to-process"

REPO_ROOT = Path(__file__).resolve().parent.parent

KAGGLE_TO_PROCESS_DIR = REPO_ROOT / "kaggle_to_process"
STAGING_DIR = REPO_ROOT / "kaggle_staging"
DOWNLOAD_ROOT = REPO_ROOT / "kaggle_results"

SHARED_SRC = REPO_ROOT / "shared"
PROCESSORS_SRC = REPO_ROOT / "processors"

KERNEL_DIR = REPO_ROOT / "kaggle"
KERNEL_METADATA_PATH = KERNEL_DIR / "kernel-metadata.json"

WAIT_AFTER_UPLOAD_ACCEPTED_SECONDS = 10

DATASET_UPLOAD_ACCEPTED_MARKERS = (
    "Dataset version is being created",
    "Dataset version created",
    "Dataset is being created",  # output khi dùng `kaggle datasets create` (dataset mới)
    "Dataset created",
)

POLL_INTERVAL_SECONDS = 30
POLL_TIMEOUT_SECONDS = 60 * 60 * 5


# =============================================================================
# Logging
# =============================================================================

log = setup_orchestration_log()


# =============================================================================
# Kaggle/API helpers
# =============================================================================

def get_kaggle_api():
    """Return authenticated Kaggle API for kernel push/status/output steps."""
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    return api


def get_kaggle_executable() -> str:
    """Prefer kaggle.exe from the active virtual environment."""
    kaggle_exe = Path(sys.executable).with_name("kaggle.exe")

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

    process.terminate()

    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def read_stdout_chars(stdout, output_queue: queue.Queue[str]) -> None:
    """Read stdout one character at a time so Kaggle progress-bar output cannot block by line."""
    try:
        while True:
            char = stdout.read(1)

            if char == "":
                break

            output_queue.put(char)
    finally:
        output_queue.put("__EOF__")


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
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=0,
        creationflags=creationflags,
    )

    assert process.stdout is not None

    output_queue: queue.Queue[str] = queue.Queue()
    thread = threading.Thread(
        target=read_stdout_chars,
        args=(process.stdout, output_queue),
        daemon=True,
    )
    thread.start()

    output_buffer = ""

    while True:
        try:
            char = output_queue.get(timeout=0.1)
        except queue.Empty:
            if process.poll() is not None and not thread.is_alive():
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

        # In vào console theo từng ký tự để giữ hiệu ứng progress-bar real-time
        # của Kaggle CLI; nội dung đầy đủ vẫn được gom vào output_buffer và
        # ghi vào file log (qua log.info) ở các mốc quan trọng bên dưới.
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


def run_kaggle_cli(command: list[str], label: str) -> str:
    """Run a kaggle CLI command to completion and return combined stdout/stderr."""
    log.info("Running: %s", " ".join(command))
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,  # tránh treo vô hạn
    )
    log.info("[%s] output:\n%s", label, result.stdout)
    if result.returncode != 0:
        raise RuntimeError(f"{label} failed (exit {result.returncode}):\n{result.stdout[-2000:]}")
    return result.stdout


# =============================================================================
# File helpers
# =============================================================================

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
    require_path_exists(PROCESSORS_SRC, "Processors source directory")

    clean_dir(STAGING_DIR)

    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
    )

    shutil.copytree(
        KAGGLE_TO_PROCESS_DIR,
        STAGING_DIR / "kaggle_to_process",
        ignore=ignore,
    )

    local_utils_dir = STAGING_DIR / "local_utils"

    shutil.copytree(
        SHARED_SRC,
        local_utils_dir / "shared",
        ignore=ignore,
    )

    shutil.copytree(
        PROCESSORS_SRC,
        local_utils_dir / "processors",
        ignore=ignore,
    )

    log.info("Copied input data from %s.", KAGGLE_TO_PROCESS_DIR)
    log.info("Built local_utils from %s and %s.", SHARED_SRC, PROCESSORS_SRC)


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

    metadata_path = STAGING_DIR / "dataset-metadata.json"

    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    log.info("Wrote dataset metadata to %s.", metadata_path)


def clear_kaggle_to_process_dir() -> None:
    clean_dir(KAGGLE_TO_PROCESS_DIR)
    log.info("Cleared %s for the next run.", KAGGLE_TO_PROCESS_DIR)


# =============================================================================
# Kernel metadata helpers
# =============================================================================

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
    metadata = read_kernel_metadata()

    kernel_slug = metadata.get("id")

    if not kernel_slug:
        raise ValueError(
            f"Missing 'id' in {KERNEL_METADATA_PATH}. "
            "Set it to something like 'quanghuylt/your-kernel-name'."
        )

    dataset_sources = metadata.get("dataset_sources") or []

    if dataset_sources != [dataset_slug]:
        metadata["dataset_sources"] = [dataset_slug]
        write_kernel_metadata(metadata)
        log.info("Set kernel metadata dataset source to %s.", dataset_slug)
    else:
        log.info("Kernel metadata already references dataset source %s.", dataset_slug)

    return kernel_slug


def get_kernel_status_value(response: Any) -> str | None:
    if isinstance(response, dict):
        return response.get("status")

    return getattr(response, "status", None)


# =============================================================================
# Prefect tasks
# =============================================================================

def dataset_exists(dataset_slug: str) -> bool:
    """
    Check whether the Kaggle dataset already exists.

    Kaggle CLI has no `datasets status` subcommand, so we use
    `datasets files <slug>` as an existence probe: it succeeds (exit 0)
    if the dataset exists, and fails (non-zero exit / 404) if it doesn't.
    """
    result = subprocess.run(
        [get_kaggle_executable(), "datasets", "files", dataset_slug],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return result.returncode == 0


@task(name="upload_dataset")
def upload_dataset_task() -> str:
    """
    Stage local files and upload them to the Kaggle Dataset.

    If the dataset already exists, push a new version (`datasets version`).
    If it does not exist (e.g. it was deleted), create it from scratch
    (`datasets create`).

    After Kaggle accepts the upload, wait 10 seconds and continue directly.
    No dataset version confirmation/check is performed.
    """
    copy_source_to_staging()
    write_dataset_metadata()

    if dataset_exists(DATASET_SLUG):
        log.info("Dataset %s exists. Creating a new version...", DATASET_SLUG)
        command = [
            get_kaggle_executable(),
            "datasets",
            "version",
            "-p",
            str(STAGING_DIR),
            "-m",
            "Automated nightly data upload",
            "--dir-mode",
            "zip",
        ]
    else:
        log.info("Dataset %s does not exist. Creating it...", DATASET_SLUG)
        command = [
            get_kaggle_executable(),
            "datasets",
            "create",
            "-p",
            str(STAGING_DIR),
            "--dir-mode",
            "zip",
        ]

    run_kaggle_upload_until_accepted(command)

    log.info("Dataset upload step finished/accepted for %s.", DATASET_SLUG)

    clear_kaggle_to_process_dir()

    return DATASET_SLUG


@task(name="push_kernel")
def push_kernel_task(dataset_slug: str) -> str:
    """Push the Kaggle kernel after ensuring metadata references the dataset."""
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


# =============================================================================
# Manual runner
# =============================================================================

def run_kaggle_tasks_once() -> Path:
    """
    Run all tasks once without requiring a Prefect flow.

    Useful for local testing:
        python orchestration/kaggle_tasks.py
    """
    dataset_slug = upload_dataset_task.fn()
    kernel_slug = push_kernel_task.fn(dataset_slug)
    poll_status_task.fn(kernel_slug)
    output_dir = pull_output_task.fn(kernel_slug)

    return output_dir


if __name__ == "__main__":
    result_dir = run_kaggle_tasks_once()
    log.info("Kaggle tasks finished. Output directory: %s", result_dir)