"""Warn when a crawler looks broken. Used by shared/email_report.py after every run.

Two checks:
- a field that is usually filled is (almost) empty in this run's scraped data, compared with
  the runs before it. It keeps warning until the field is filled again, or until the field is
  added to FIELD_ALERT_IGNORE in shared/config.py (for a field the website removed on purpose).
  The warning says whether the field is gone from the data (the website removed it) or still
  there but empty (the crawler reads it wrong).
- a crawler ran but did not see a single job, new or already scraped.

    python shared/crawl_health.py      check the latest run
"""
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared.config import FIELD_ALERT_IGNORE
from shared.run_report import LOGS_DIR, read_log

BRONZE = ROOT / "data" / "bronze"
MIN_ROWS = 10        # fewer rows say nothing: a small run is checked together with the runs before it
BASELINE_RUNS = 10   # "usually" = in the 10 runs before the field became empty
USUALLY_FILLED = 0.8
NOW_EMPTY = 0.9
LOOKBACK_DAYS = 120  # how far back a field that stays empty is followed
FILE_TIME = re.compile(r"data_(\d{8}_\d{6})\.jsonl$")
# log lines that show the crawler saw a job, new or already scraped
SEEN = re.compile(r"Saved|Skip|Scraping job|Clicked Comment on post|jobs on page: [1-9]|Found [1-9]")


def _empty(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or (isinstance(value, (list, dict)) and not value)


@lru_cache(maxsize=None)
def _file_stats(path: Path) -> tuple[int, Counter, Counter]:
    """(rows, {field: rows where it is filled}, {field: rows where it exists}) of one scraped file."""
    rows, filled, present = 0, Counter(), Counter()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                rows += 1
                filled.update(k for k, v in record.items() if not _empty(v))
                present.update(record.keys())
    return rows, filled, present


def _files(platform: str) -> list[tuple[datetime, Path]]:
    """Scraped files of one platform, newest first."""
    found = []
    for path in (BRONZE / platform).glob("date=*/data_*.jsonl"):
        match = FILE_TIME.search(path.name)
        if match:
            found.append((datetime.strptime(match[1], "%Y%m%d_%H%M%S"), path))
    return sorted(found, reverse=True)


class _Chunk:
    """Rows of one or more neighbouring runs, at least MIN_ROWS of them when possible."""

    def __init__(self):
        self.rows, self.filled, self.present, self.runs, self.oldest = 0, Counter(), Counter(), 0, None

    def add(self, when: datetime, path: Path) -> None:
        rows, filled, present = _file_stats(path)
        if rows:
            self.rows += rows
            self.filled += filled
            self.present += present
            self.runs += 1
            self.oldest = when

    def empty_share(self, field: str) -> float:
        return 1 - self.filled[field] / self.rows


def _chunks(platform: str, start: datetime, end: datetime) -> list[_Chunk]:
    """This run's rows first, then the older runs, back to LOOKBACK_DAYS."""
    files = [f for f in _files(platform) if f[0] <= end and f[0] >= end - timedelta(days=LOOKBACK_DAYS)]
    chunks, current = [], _Chunk()
    for when, path in files:
        if not chunks and when < start:  # past this run's own files
            if current.runs == 0:
                return []  # nothing scraped in this run
            if current.rows >= MIN_ROWS:
                chunks.append(current)
                current = _Chunk()
        elif chunks and current.rows >= MIN_ROWS:
            chunks.append(current)
            current = _Chunk()
        current.add(when, path)
    if current.rows >= MIN_ROWS:
        chunks.append(current)
    return chunks


def field_alerts(platform: str, start: datetime, end: datetime) -> list[dict]:
    chunks = _chunks(platform, start, end)
    if not chunks:
        return []
    ignore = set(FIELD_ALERT_IGNORE.get(platform, []))
    alerts = []
    for field in sorted(set().union(*(c.filled for c in chunks)) - ignore):
        i = 0
        while i < len(chunks) and chunks[i].empty_share(field) >= NOW_EMPTY:
            i += 1
        if i == 0 or i == len(chunks):
            continue  # filled now, or never filled in the period
        baseline = _Chunk()
        for chunk in chunks[i:]:
            baseline.rows += chunk.rows
            baseline.filled += chunk.filled
            baseline.runs += chunk.runs
            if baseline.runs >= BASELINE_RUNS:
                break
        before = 1 - baseline.empty_share(field)
        if before >= USUALLY_FILLED:
            alerts.append({
                "platform": platform, "field": field, "before": before, "now": 1 - chunks[0].empty_share(field),
                "rows": chunks[0].rows, "since": chunks[i - 1].oldest,
                # gone from the data: the website no longer sends it. Still there but empty: the crawler reads it wrong.
                "gone": chunks[0].present[field] / chunks[0].rows < 1 - NOW_EMPTY,
            })
    return alerts


def nothing_seen(run_dir: Path, platform: str) -> bool:
    """True if the crawler wrote a log but no line shows that it saw a job."""
    log = run_dir / "crawling" / f"{platform}.log"
    lines = read_log(log) if log.exists() else []
    return bool(lines) and not any(SEEN.search(message) for _, _, message in lines)


def check(run: dict) -> list[dict]:
    """Warnings for one run from shared/run_report.parse_run. Each has platform and message."""
    start = datetime.strptime(run["started"], "%Y-%m-%d %H:%M:%S")
    end = datetime.strptime(run["ended"], "%Y-%m-%d %H:%M:%S")
    run_dir = LOGS_DIR / run["run_id"]
    alerts = []
    for crawl in run["crawl"]:
        platform = crawl["platform"]
        if crawl["status"] in ("success", "timeout") and nothing_seen(run_dir, platform):
            alerts.append({"platform": platform, "field": "",
                           "message": "chạy xong nhưng không thấy job nào, kể cả job đã cào: trang danh sách có thể bị chặn hoặc đổi giao diện"})
        for a in field_alerts(platform, start, end):
            since = "" if a["since"] >= start else f", trống từ {a['since']:%d/%m}"
            what = ("không còn xuất hiện trong dữ liệu, có thể trang đã gỡ trường này" if a["gone"]
                    else "vẫn có nhưng bị trống, crawler có thể đang đọc sai")
            a["message"] = (f"trường '{a['field']}' {what}. Thường có dữ liệu ({a['before']:.0%}), giờ còn "
                            f"{a['now']:.0%} trong {a['rows']} dòng gần nhất{since}")
            alerts.append(a)
    return alerts


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from shared.run_report import parse_run, run_dirs

    latest = next(run for d in reversed(run_dirs()) if (run := parse_run(d)) and run["crawl"])
    print(latest["run_id"])
    for alert in check(latest) or [{"platform": "-", "message": "không có cảnh báo"}]:
        print(f"  {alert['platform']}: {alert['message']}")
