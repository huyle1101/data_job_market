"""Read the log folder of a pipeline run back into numbers.

Everything comes from the log files, so old runs can be read the same way as the
current one. Used by shared/email_report.py and shared/sheets_report.py.

    python shared/run_report.py            print a summary of the latest run
    python shared/run_report.py 2026-12-13/12-47-19
"""
import ast
import re
import sys
from datetime import datetime
from pathlib import Path

LOGS_DIR = Path(__file__).resolve().parent.parent / "logs"

# crawling lines: "2026-12-13 12:52:04,613 - INFO - msg"; the others: "[2026-12-13 13:47:47] [INFO] -> msg"
LINE = re.compile(r"^\[?(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:,\d+)?\]? (?:- |\[)(\w+)\]? (?:-> |- )?(.*)")
SAVED = re.compile(r"\bSaved(?: data\b|:)")
FINISHED = re.compile(r"^(?:Script finished|Scraper finished|Script complete)")
# written by shared/crawl_utils.py when a crawler stops itself
TIME_LIMIT = re.compile(r"^Script finished: reached the time limit")
# "Finalize's explicit result: {...}", "Vector pipeline result: {...}", "dbt: {...}" (resume.py)
RESULT = re.compile(r"^([^{]*): (\{'(?:script|stage)': .*\})$")
LOADED = re.compile(r"Loaded (\d+)/(\d+) rows into")

# steps whose result has no elapsed_seconds: (first line, last line)
STEP_TIMES = {
    # runs before 12/2026 ran the extraction on Kaggle, as the step "kaggle_pipeline"
    "extraction": (("Starting extraction", "Starting Kaggle pipeline"), ("Extraction f", "Kaggle pipeline f")),
    "finalize": ("Starting finalize", "Finalize f"),
    "staging": ("Starting staging", "Staging"),
    "backup": ("Starting backup step", "Backup"),
    "chunking_and_insert": ("Starting chunking and insert", "Chunking and insert f"),
    "backfill_embeddings": ("Starting backfill embeddings", "Backfill embeddings f"),
    "minio_sync": ("Starting MinIO sync", "MinIO sync's explicit result"),
}
STEP_NAMES = {"main schema backup": "backup", "dbt build": "dbt_build", "kaggle_pipeline": "extraction"}
# one of these means the run got through its last real stage
END_MARKS = ("Vector pipeline finished", "Shutdown's explicit result", "Embeddings:", "Backup's explicit result",
             "dbt build's explicit result")


def _time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")


def read_log(path: Path) -> list[tuple[datetime, str, str]]:
    lines = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            match = LINE.match(line)
            if match:
                lines.append((_time(match[1]), match[2], match[3].strip()))
    return lines


def _seconds(lines) -> float:
    return (lines[-1][0] - lines[0][0]).total_seconds() if lines else 0


def _parse_results(lines) -> tuple[dict, dict]:
    """Result dicts the orchestrator logged: ({platform: result}, {step: result})."""
    crawl, steps = {}, {}
    for _, _, message in lines:
        match = RESULT.match(message)
        if not match:
            continue
        try:
            result = ast.literal_eval(match[2])
        except (ValueError, SyntaxError):
            continue
        name = result.get("stage") or result["script"]
        if match[1].startswith("Crawling"):
            crawl["vietnamworks" if name == "vnw_api.py" else name.removesuffix("_nodriver.py")] = result
        elif name != "shutdown":
            steps[STEP_NAMES.get(name, name.removesuffix(".py"))] = result

    for name, (start, end) in STEP_TIMES.items():
        if name in steps and "elapsed_seconds" not in steps[name]:
            begin = next((i for i, l in enumerate(lines) if l[2].startswith(start)), None)
            if begin is not None:
                stop = next((l[0] for l in lines[begin + 1:] if l[2].startswith(end)), None)
                if stop:
                    steps[name]["elapsed_seconds"] = (stop - lines[begin][0]).total_seconds()
    return crawl, steps


def _crawl_row(platform: str, lines, result: dict | None) -> dict:
    saved = sum(1 for l in lines if l[1] == "INFO" and SAVED.search(l[2]))
    finished = any(FINISHED.match(l[2]) for l in lines)
    reported = (result or {}).get("status")
    note = (result or {}).get("error", "")
    if any(TIME_LIMIT.match(l[2]) for l in lines):
        status, note = "timeout", "stopped at the time limit"
    elif finished:
        # Older runs reported "failed" when the process crashed on exit, after all jobs were saved.
        status, note = "success", "crashed on exit, after finishing" if reported == "failed" else (result or {}).get("note", "")
    elif reported == "timeout":
        status, note = "timeout", "stopped at the time limit"
    elif reported:
        status = reported
    else:
        status = "incomplete"
    return {"platform": platform, "status": status, "jobs_saved": saved, "minutes": round(_seconds(lines) / 60, 1),
            "errors": sum(1 for l in lines if l[1] == "ERROR"), "note": note[:300]}


def parse_run(run_dir: Path) -> dict | None:
    """Numbers of one run, or None if the folder holds no crawl and no orchestration log
    (shared/backup_utils.py run on its own also creates a run folder)."""
    files = {}
    for path in sorted(run_dir.glob("*/*.log")):
        files[(path.parent.name, path.stem)] = read_log(path)
    orchestration = files.get(("orchestration", "orchestration"), [])
    if not orchestration and not any(group == "crawling" and lines for (group, _), lines in files.items()):
        return None

    crawl_results, steps = _parse_results(orchestration)
    crawl = [_crawl_row(name, lines, crawl_results.get(name)) for (group, name), lines in files.items()
             if group == "crawling"]
    logged = {c["platform"] for c in crawl}
    for name, result in crawl_results.items():  # a crawler that died before writing any log
        if name not in logged:
            crawl.append(_crawl_row(name, [], result))

    step_rows = [{"step": name, "status": r.get("status", ""), "minutes": round(r.get("elapsed_seconds", 0) / 60, 1),
                  "note": str(r.get("error") or r.get("reason") or "")[:300]} for name, r in steps.items()]

    loaded = [LOADED.search(l[2]) for l in files.get(("process", "uni_processor"), [])]
    loaded = [m for m in loaded if m]

    # the old Kaggle logs (runs before 12/2026) are in UTC, so they cannot be compared with the local ones
    local = [lines for (group, _), lines in files.items() if group != "kaggle" and lines]
    started = datetime.strptime(f"{run_dir.parent.name} {run_dir.name}", "%Y-%m-%d %H-%M-%S")
    ended = max((lines[-1][0] for lines in local), default=started)

    if any("ENTERED MAIN ORCHESTRATOR" in l[2] or l[2].startswith("Starting main orchestrator") for l in orchestration):
        kind = "pipeline"
    else:
        kind = "resume" if orchestration else "crawl only"

    bad_steps = [s["step"] for s in step_rows if s["status"] in ("failed", "timeout")]
    # A crawler stopped at its time limit has still saved its jobs, so it only counts as a problem with 0 jobs
    bad_crawlers = [c["platform"] for c in crawl
                    if c["status"] in ("failed", "incomplete") or (c["status"] == "timeout" and not c["jobs_saved"])]
    complete = any(l[2].startswith(END_MARKS) for l in orchestration)
    if bad_steps:
        result = "failed"
    elif kind != "crawl only" and not complete:
        result = "incomplete"
    else:
        result = "warning" if bad_crawlers else "success"

    return {
        "run_id": f"{run_dir.parent.name}/{run_dir.name}",
        "started": started.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": kind,
        "result": result,
        "ended": ended.strftime("%Y-%m-%d %H:%M:%S"),
        "minutes": round((ended - started).total_seconds() / 60, 1),
        "jobs_saved": sum(c["jobs_saved"] for c in crawl),
        "rows_loaded": sum(int(m[1]) for m in loaded) if loaded else "",
        "problems": ", ".join(bad_steps + bad_crawlers),
        "crawl": crawl,
        "steps": step_rows,
        "logs": [
            {
                "group": group, "log": name, "lines": len(lines),
                "warnings": sum(1 for l in lines if l[1] == "WARNING"),
                "errors": sum(1 for l in lines if l[1] == "ERROR"),
                "minutes": round(_seconds(lines) / 60, 1),
                "last_error": next((l[2] for l in reversed(lines) if l[1] == "ERROR"), "")[:300],
            }
            for (group, name), lines in files.items()
        ],
    }


def run_dirs() -> list[Path]:
    """Every logs/YYYY-MM-DD/HH-MM-SS folder, oldest first."""
    return sorted(d for d in LOGS_DIR.glob("20??-??-??/??-??-??") if d.is_dir())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    target = LOGS_DIR / sys.argv[1] if len(sys.argv) > 1 else run_dirs()[-1]
    report = parse_run(target)
    if report is None:
        raise SystemExit(f"{target} has no crawl or orchestration log")
    for key, value in report.items():
        if isinstance(value, list):
            print(f"{key}:")
            for row in value:
                print("   ", row)
        else:
            print(f"{key}: {value}")
