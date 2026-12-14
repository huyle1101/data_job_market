"""Copy data/, logs/ and wts_logs/ to the MinIO container on the server.

The pipeline keeps writing to the local disk; this uploads copies and never deletes
anything in MinIO. Local log files older than 30 days are deleted, but only by
prune_logs() and only when MinIO holds the same file.

    python shared/minio_sync.py --dry-run     only count what would be uploaded
    python shared/minio_sync.py               upload new and changed files
    python shared/minio_sync.py --restore data/silver/topcv    download missing files of a folder
    python shared/minio_sync.py --prune-logs  upload, then delete local logs older than 30 days

Settings in .env: MINIO_ENDPOINT, MINIO_ACCESS_KEY, MINIO_SECRET_KEY
"""
import argparse
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import urllib3
from dotenv import load_dotenv
from minio import Minio

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# local folder -> (bucket, prefix inside the bucket)
TARGETS = {
    "data": ("job-market-data", ""),
    "logs": ("job-market-logs", "runs/"),
    "wts_logs": ("job-market-logs", "wts/"),
}
LOG_FOLDERS = ("logs", "wts_logs")  # the only folders prune_logs may delete from; never data/
LOG_RETENTION_DAYS = 30
MAX_FAILURES_IN_A_ROW = 5  # the server is gone or the bucket is full: stop instead of trying every file


def get_client() -> Minio:
    return Minio(
        os.environ["MINIO_ENDPOINT"],
        access_key=os.environ["MINIO_ACCESS_KEY"],
        secret_key=os.environ["MINIO_SECRET_KEY"],
        secure=False,
        # the SDK waits 5 minutes per request by default, too long for a step that must not block the flow
        http_client=urllib3.PoolManager(
            timeout=urllib3.Timeout(connect=10, read=60),
            retries=urllib3.Retry(total=2, backoff_factor=1),
        ),
    )


def is_synced(path: Path, obj) -> bool:
    """True if the MinIO copy has the same size and is not older than the local file."""
    if obj is None:
        return False
    stat = path.stat()
    modified = datetime.fromtimestamp(stat.st_mtime, timezone.utc).replace(microsecond=0)
    return obj.size == stat.st_size and obj.last_modified >= modified


def list_remote(client: Minio, bucket: str, prefix: str) -> dict:
    return {o.object_name: o for o in client.list_objects(bucket, prefix=prefix, recursive=True)}


def sync(client: Minio, dry_run: bool = False) -> dict:
    """Upload every new or changed file. One failed file does not stop the others."""
    uploaded, skipped, failed, in_a_row = 0, 0, [], 0
    for folder, (bucket, prefix) in TARGETS.items():
        base = ROOT / folder
        remote = list_remote(client, bucket, prefix)
        for path in sorted(p for p in base.rglob("*") if p.is_file()):
            key = prefix + path.relative_to(base).as_posix()
            try:
                if is_synced(path, remote.get(key)):
                    skipped += 1
                    continue
                if not dry_run:
                    client.fput_object(bucket, key, str(path))
                uploaded += 1
                in_a_row = 0
            except Exception as e:
                failed.append(f"{path}: {e}")
                in_a_row += 1
                if in_a_row >= MAX_FAILURES_IN_A_ROW:
                    failed.append(f"Stopped after {in_a_row} failures in a row")
                    return {"uploaded": uploaded, "skipped": skipped, "failed": failed}
    return {"uploaded": uploaded, "skipped": skipped, "failed": failed}


def prune_logs(client: Minio, days: int = LOG_RETENTION_DAYS) -> dict:
    """Delete local log files not modified for `days` days, if MinIO holds the same file."""
    cutoff = (datetime.now() - timedelta(days=days)).timestamp()
    deleted, kept = 0, 0
    for folder in LOG_FOLDERS:
        bucket, prefix = TARGETS[folder]
        base = ROOT / folder
        remote = list_remote(client, bucket, prefix)
        for path in [p for p in base.rglob("*") if p.is_file()]:
            if path.stat().st_mtime >= cutoff:
                continue
            if is_synced(path, remote.get(prefix + path.relative_to(base).as_posix())):
                path.unlink()
                deleted += 1
                # remove the folders this leaves empty, up to but not including logs/ itself
                for parent in path.parents:
                    if parent == base or any(parent.iterdir()):
                        break
                    parent.rmdir()
            else:
                kept += 1  # old, but not safely in MinIO
    return {"deleted": deleted, "kept_not_in_minio": kept}


def restore(client: Minio, target: str) -> int:
    """Download a folder. Files that already exist locally are left alone."""
    folder, _, rest = target.replace("\\", "/").strip("/").partition("/")
    bucket, prefix = TARGETS[folder]
    count = 0
    for key, obj in list_remote(client, bucket, prefix + (rest + "/" if rest else "")).items():
        dest = ROOT / folder / key[len(prefix):]
        if not dest.exists():
            client.fget_object(bucket, key, str(dest))
            # otherwise the file would look newer than its MinIO copy and be uploaded again
            os.utime(dest, (obj.last_modified.timestamp(),) * 2)
            count += 1
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--restore", metavar="FOLDER")
    parser.add_argument("--prune-logs", action="store_true")
    args = parser.parse_args()

    client = get_client()
    if args.restore:
        print(f"Restored {restore(client, args.restore)} files")
    else:
        result = sync(client, args.dry_run)
        verb = "Would upload" if args.dry_run else "Uploaded"
        print(f"{verb} {result['uploaded']}, skipped {result['skipped']}, failed {len(result['failed'])}")
        for line in result["failed"]:
            print("  ", line)
        if result["failed"]:
            raise SystemExit(1)
        if args.prune_logs and not args.dry_run:
            print(f"Old local logs: {prune_logs(client)}")
