import subprocess
import os
from dotenv import load_dotenv
os.load_dotenv()
import glob
import logging
from datetime import datetime
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.log_utils import setup_backup_log


DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("PG_PORT")
SCHEMAS_TO_BACKUP = os.getenv("SCHEMAS_TO_BACKUP").split(",") 
BACKUP_DIR = os.getenv("BACKUP_DIR")
KEEP_LAST_N = 2 
DUMP_TIMEOUT_SECONDS = 1200
PGPASSWORD = os.getenv("DB_PASSWORD")

os.makedirs(BACKUP_DIR, exist_ok=True)

log = setup_backup_log()

def backup_database() -> bool:
    """Run pg_dump for the specified schemas. Returns True on success."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_file = os.path.join(BACKUP_DIR, f"{DB_NAME}_{timestamp}.dump")

    cmd = [
        "pg_dump",
        "-h", DB_HOST,
        "-p", DB_PORT,
        "-U", DB_USER,
        "-Fc",
        "-f", backup_file,
    ]

    for schema in SCHEMAS_TO_BACKUP:
        cmd.extend(["-n", schema])

    cmd.append(DB_NAME)

    env = os.environ.copy()
    if PGPASSWORD:
        env["PGPASSWORD"] = PGPASSWORD

    log.info(f"Starting backup of schemas {SCHEMAS_TO_BACKUP} -> {backup_file}")

    try:
        result = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=DUMP_TIMEOUT_SECONDS,
        )

        if result.returncode == 0 and os.path.exists(backup_file) and os.path.getsize(backup_file) > 0:
            size_mb = os.path.getsize(backup_file) / (1024 * 1024)
            log.info(f"Backup SUCCEEDED: {backup_file} ({size_mb:.2f} MB)")
            return True
        else:
            log.error(f"Backup FAILED. returncode={result.returncode}, stderr={result.stderr.strip()}")
            return False

    except subprocess.TimeoutExpired:
        log.error(f"Backup TIMED OUT after {DUMP_TIMEOUT_SECONDS}s")
        return False
    except FileNotFoundError:
        log.error("pg_dump command not found. Check that PostgreSQL client tools are installed and in PATH.")
        return False
    except Exception as e:
        log.error(f"Unexpected error during backup: {e}")
        return False


def cleanup_old_backups():
    """Keep only the KEEP_LAST_N most recent backup files; delete the rest."""
    pattern = os.path.join(BACKUP_DIR, f"{DB_NAME}_*.dump")
    files = glob.glob(pattern)

    # Sort by modification time, newest first
    files.sort(key=os.path.getmtime, reverse=True)

    files_to_remove = files[KEEP_LAST_N:]

    if not files_to_remove:
        log.info(f"Nothing to remove, {len(files)} backup(s) present (limit: {KEEP_LAST_N}).")
        return

    for filepath in files_to_remove:
        try:
            os.remove(filepath)
            log.info(f"Removed old backup: {filepath}")
        except Exception as e:
            log.error(f"Failed to remove {filepath}: {e}")


def run_backup_step() -> bool:
    """
    Main entry point to call from the orchestration workflow.
    Returns True/False so the orchestration can decide whether to raise an error.
    """
    success = backup_database()
    if success:
        cleanup_old_backups()
    else:
        log.error("Backup step failed - manual investigation required.")
    return success


if __name__ == "__main__":
    ok = run_backup_step()
    exit(0 if ok else 1)