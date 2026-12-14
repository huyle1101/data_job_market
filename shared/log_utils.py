import logging
from datetime import datetime
from pathlib import Path


DATE_FORMAT = "%Y-%m-%d"
TIME_FORMAT = "%H-%M-%S"


def _get_logs_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "logs"


def create_run_dir() -> Path:
    now = datetime.now()
    run_date = now.strftime(DATE_FORMAT)
    run_id = now.strftime(TIME_FORMAT)
    run_dir = _get_logs_dir() / run_date / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _get_latest_run_dir() -> Path:
    logs_dir = _get_logs_dir()
    run_dirs = []

    if not logs_dir.exists():
        raise FileNotFoundError("Logs directory not found. Call create_run_dir() before setting up loggers.")

    for date_dir in logs_dir.iterdir():
        if not date_dir.is_dir():
            continue

        try:
            run_date = datetime.strptime(date_dir.name, DATE_FORMAT).date()
        except ValueError:
            continue

        for run_dir in date_dir.iterdir():
            if not run_dir.is_dir():
                continue

            try:
                run_time = datetime.strptime(run_dir.name, TIME_FORMAT).time()
            except ValueError:
                continue

            run_dirs.append((datetime.combine(run_date, run_time), run_dir))

    if not run_dirs:
        raise FileNotFoundError("No valid run directory found. Call create_run_dir() before setting up loggers.")

    return max(run_dirs, key=lambda item: item[0])[1]


def get_run_log_dir(task_name: str) -> Path:
    """The folder of one task inside the current run, e.g. logs/2026-12-13/12-47-19/crawling."""
    log_dir = _get_latest_run_dir() / task_name
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _get_log_file(task_name: str, source_name: str) -> Path:
    return get_run_log_dir(task_name) / f"{source_name}.log"


def _setup_logger(logger_name: str, log_file: Path, formatter: logging.Formatter, propagate: bool | None = None) -> logging.Logger:
    log = logging.getLogger(logger_name)
    log.setLevel(logging.INFO)

    if propagate is not None:
        log.propagate = propagate

    # Replace old file handlers so a new pipeline run never writes to a previous run.
    for handler in log.handlers[:]:
        if isinstance(handler, logging.FileHandler):
            handler.close()
            log.removeHandler(handler)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    log.addHandler(file_handler)
    return log


def setup_crawler_log(source_name: str) -> logging.Logger:
    log_file = _get_log_file("crawling", source_name)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    return _setup_logger(f"crawling.{source_name}", log_file, formatter, propagate=False)


def setup_process_log(source_name: str) -> logging.Logger:
    log_file = _get_log_file("process", source_name)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"process.{source_name}", log_file, formatter, propagate=False)


def setup_orchestration_log(source_name: str = "orchestration") -> logging.Logger:
    log_file = _get_log_file("orchestration", source_name)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"orchestration.{source_name}", log_file, formatter)


def setup_testing_log(source_name: str = "testing") -> logging.Logger:
    log_file = _get_log_file("testing", source_name)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"testing.{source_name}", log_file, formatter)


def setup_backup_log(source_name: str = "backup") -> logging.Logger:
    log_file = _get_log_file("backup", source_name)
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    return _setup_logger(f"backup.{source_name}", log_file, formatter)