"""
kaggle_tasks.py — Kaggle nightly automation
===========================================

Pipeline:
1. Stage local data + local utils into kaggle_staging/
2. Push a new version to an existing Kaggle Dataset by Kaggle CLI
3. Push Kaggle kernel
4. Poll kernel status until complete/error/timeout
5. Pull kernel output back to local machine

Important:
- This file is for a recurring/nightly pipeline.
- The Kaggle Dataset must already exist.
- This file intentionally does NOT call api.dataset_create_version().
- This file intentionally does NOT call api.dataset_create_new().
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from prefect import task


# =============================================================================
# Config
# =============================================================================

DATASET_SLUG = "quanghuylt/job-market-kaggle-to-process"

REPO_ROOT = Path(__file__).resolve().parent.parent

KAGGLE_TO_PROCESS_DIR = REPO_ROOT / "kaggle_to_process"
STAGING_DIR = REPO_ROOT / "kaggle_staging"
DOWNLOAD_ROOT = REPO_ROOT / "kaggle_results"

SHARED_SRC = REPO_ROOT / "shared"
PROCESSORS_SRC = REPO_ROOT / "processors"

KERNEL_DIR = REPO_ROOT / "kaggle"
KERNEL_METADATA_PATH = KERNEL_DIR / "kernel-metadata.json"

DATASET_UPLOAD_TIMEOUT_SECONDS = 60 * 30
POLL_INTERVAL_SECONDS = 30
POLL_TIMEOUT_SECONDS = 60 * 60 * 3


# =============================================================================
# Logging
# =============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] -> %(message)s",
)

logger = logging.getLogger(__name__)


# =============================================================================
# Kaggle helpers
# =============================================================================

def get_kaggle_api():
    """Return authenticated Kaggle API for kernel push/status/output steps."""
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    return api


def get_kaggle_executable() -> str:
    """
    Prefer the kaggle.exe inside the active virtual environment.

    On Windows, if Python is:
        F:\\repo\\venv\\Scripts\\python.exe
    then Kaggle is usually:
        F:\\repo\\venv\\Scripts\\kaggle.exe

    If it is not there, fall back to the kaggle command from PATH.
    """
    kaggle_exe = Path(sys.executable).with_name("kaggle.exe")

    if kaggle_exe.exists():
        return str(kaggle_exe)

    return "kaggle"


def run_command(command: list[str], timeout_seconds: int) -> None:
    """
    Run a command while streaming output directly to the terminal.

    This avoids the Kaggle Python API hang around dataset_create_version().
    A timeout prevents the nightly job from hanging forever.
    """
    logger.info("Running command: %s", " ".join(command))

    try:
        completed = subprocess.run(
            command,
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(
            f"Command timed out after {timeout_seconds}s: {' '.join(command)}"
        ) from error

    if completed.returncode != 0:
        raise RuntimeError(
            f"Command failed with exit code {completed.returncode}: {' '.join(command)}"
        )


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

    logger.info("Copied input data from %s.", KAGGLE_TO_PROCESS_DIR)
    logger.info("Built local_utils from %s and %s.", SHARED_SRC, PROCESSORS_SRC)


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

    logger.info("Wrote dataset metadata to %s.", metadata_path)


def clear_kaggle_to_process_dir() -> None:
    clean_dir(KAGGLE_TO_PROCESS_DIR)
    logger.info("Cleared %s for the next run.", KAGGLE_TO_PROCESS_DIR)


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
    Make sure kaggle/kernel-metadata.json references the uploaded dataset.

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

    if dataset_slug not in dataset_sources:
        dataset_sources.append(dataset_slug)
        metadata["dataset_sources"] = dataset_sources
        write_kernel_metadata(metadata)
        logger.info("Added dataset source %s to kernel metadata.", dataset_slug)
    else:
        logger.info("Kernel metadata already contains dataset source %s.", dataset_slug)

    return kernel_slug


def get_kernel_status_value(response: Any) -> str | None:
    if isinstance(response, dict):
        return response.get("status")

    return getattr(response, "status", None)


# =============================================================================
# Prefect tasks
# =============================================================================

@task(name="upload_dataset")
def upload_dataset_task() -> str:
    """
    Stage local files and upload them as a new version of an existing Kaggle Dataset.

    Uses Kaggle CLI instead of api.dataset_create_version() because the Python
    API can hang after uploading files.
    """
    copy_source_to_staging()
    write_dataset_metadata()

    logger.info("Creating new Kaggle Dataset version for %s...", DATASET_SLUG)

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

    run_command(
        command=command,
        timeout_seconds=DATASET_UPLOAD_TIMEOUT_SECONDS,
    )

    logger.info("Uploaded new Kaggle Dataset version for %s.", DATASET_SLUG)

    clear_kaggle_to_process_dir()

    return DATASET_SLUG


@task(name="push_kernel")
def push_kernel_task(dataset_slug: str) -> str:
    """Push the Kaggle kernel after ensuring metadata references the dataset."""
    api = get_kaggle_api()

    require_path_exists(KERNEL_DIR, "Kernel directory")
    require_path_exists(KERNEL_METADATA_PATH, "Kernel metadata file")

    kernel_slug = sync_kernel_dataset_source(dataset_slug)

    logger.info("Pushing Kaggle kernel from %s...", KERNEL_DIR)
    api.kernels_push(str(KERNEL_DIR))

    logger.info("Pushed Kaggle kernel: %s", kernel_slug)

    return kernel_slug


@task(name="poll_kernel_status", retries=0)
def poll_status_task(kernel_slug: str) -> str:
    """Poll the Kaggle kernel until it completes, errors, gets cancelled, or times out."""
    api = get_kaggle_api()

    elapsed = 0

    while elapsed < POLL_TIMEOUT_SECONDS:
        response = api.kernels_status(kernel_slug)
        status = get_kernel_status_value(response)

        logger.info("Kernel status: %s | elapsed=%ss", status, elapsed)

        if status == "complete":
            logger.info("Kaggle kernel completed successfully: %s", kernel_slug)
            return status

        if status in {"error", "cancelled", "cancelAcknowledged"}:
            raise RuntimeError(
                f"Kaggle kernel finished with status '{status}', not 'complete'. "
                f"Kernel: {kernel_slug}"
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
    api = get_kaggle_api()

    clean_dir(DOWNLOAD_ROOT)

    logger.info("Pulling Kaggle kernel output for %s...", kernel_slug)
    api.kernels_output(kernel_slug, path=str(DOWNLOAD_ROOT))

    logger.info("Pulled Kaggle kernel output to %s.", DOWNLOAD_ROOT)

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
    logger.info("Kaggle tasks finished. Output directory: %s", result_dir)
