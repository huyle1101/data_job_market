import logging
from datetime import datetime
from pathlib import Path


RUN_ID_FORMAT = "%Y-%m-%d/%H-%M-%S"


def create_run_id() -> str:
    return datetime.now().strftime(RUN_ID_FORMAT)


def _resolve_run_id(run_id: str | None) -> str:
    run_id = run_id or create_run_id()
    datetime.strptime(run_id, RUN_ID_FORMAT)  # Validate the expected run_id format.
    return run_id


def _get_log_file(task_name: str, source_name: str, run_id: str | None) -> Path:
    base_dir = Path(__file__).resolve().parent.parent
    date_str, time_str = _resolve_run_id(run_id).split("/")
    log_dir = base_dir / "logs" / date_str / time_str / task_name
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{source_name}.log"


def _setup_logger(logger_name: str, log_file: Path, formatter: logging.Formatter, propagate: bool | None = None) -> logging.Logger:
    log = logging.getLogger(logger_name)
    log.setLevel(logging.INFO)

    if propagate is not None:
        log.propagate = propagate

    # Replace old file handlers so a new pipeline run never writes to a previous run's file.
    for handler in log.handlers[:]:
        if isinstance(handler, logging.FileHandler):
            handler.close()
            log.removeHandler(handler)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    log.addHandler(file_handler)
    return log


def setup_crawler_log(source_name: str, run_id: str | None = None) -> logging.Logger:
    log_file = _get_log_file("crawling", source_name, run_id)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    return _setup_logger(f"crawling.{source_name}", log_file, formatter, propagate=False)


def setup_process_log(source_name: str, run_id: str | None = None) -> logging.Logger:
    log_file = _get_log_file("process", source_name, run_id)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"process.{source_name}", log_file, formatter, propagate=False)


def setup_orchestration_log(source_name: str = "orchestration", run_id: str | None = None) -> logging.Logger:
    log_file = _get_log_file("orchestration", source_name, run_id)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"orchestration.{source_name}", log_file, formatter)


def setup_testing_log(source_name: str = "testing", run_id: str | None = None) -> logging.Logger:
    log_file = _get_log_file("testing", source_name, run_id)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"testing.{source_name}", log_file, formatter)


def setup_backup_log(source_name: str = "backup", run_id: str | None = None) -> logging.Logger:
    log_file = _get_log_file("backup", source_name, run_id)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"backup.{source_name}", log_file, formatter)