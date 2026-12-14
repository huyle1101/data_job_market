"""Append the numbers of pipeline runs to a Google Sheet, for charts.

Four tabs, created if missing: runs (one row per run), crawl (one per platform per run),
steps (one per stage per run), logs (one per log file per run). Only totals and the last
error message are sent, never whole log files.

Every local run that a tab does not have yet is added, so a run whose upload failed is
caught up by the next one, and the first call loads the whole history.

    python shared/sheets_report.py --dry-run    only count the rows
    python shared/sheets_report.py

Settings in .env: GOOGLE_SHEETS_ID (from the sheet's URL), GOOGLE_SERVICE_ACCOUNT_FILE
(path of the service account's JSON key, kept outside the repo). The sheet must be shared
with the service account's email as an editor.
"""
import os
import sys
from itertools import groupby
from pathlib import Path

import certifi
import requests
from dotenv import load_dotenv
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.service_account import Credentials

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared.run_report import parse_run, run_dirs

load_dotenv(ROOT / ".env")

API = "https://sheets.googleapis.com/v4/spreadsheets"
COLUMNS = {
    "runs": ["run_id", "started", "kind", "result", "ended", "minutes", "jobs_saved", "rows_loaded", "problems"],
    "crawl": ["run_id", "started", "platform", "status", "jobs_saved", "minutes", "errors", "note"],
    "steps": ["run_id", "started", "step", "status", "minutes", "note"],
    "logs": ["run_id", "started", "group", "log", "lines", "warnings", "errors", "minutes", "last_error"],
}
ROWS_PER_REQUEST = 2000
TIMEOUT = 60


def is_configured() -> bool:
    return bool(os.getenv("GOOGLE_SHEETS_ID") and os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE"))


def get_session() -> AuthorizedSession:
    credentials = Credentials.from_service_account_file(
        os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"], scopes=["https://www.googleapis.com/auth/spreadsheets"])
    # Use the venv's certificates: REQUESTS_CA_BUNDLE on this machine points into another Python install
    auth = requests.Session()
    auth.verify = certifi.where()
    session = AuthorizedSession(credentials, auth_request=Request(auth))
    session.verify = certifi.where()
    return session


def _call(session, method: str, path: str, **kwargs) -> dict:
    response = session.request(method, f"{API}/{os.environ['GOOGLE_SHEETS_ID']}{path}", timeout=TIMEOUT, **kwargs)
    if not response.ok:
        raise RuntimeError(f"Google Sheets {response.status_code}: {response.text[:300]}")
    return response.json()


def _cell(value):
    """Cells are sent as if typed in, so that dates become dates. Text taken from logs must
    then not start a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "'"):
        return "'" + value
    return value


def _rows(run: dict, tab: str) -> list[list]:
    items = [run] if tab == "runs" else [{"run_id": run["run_id"], "started": run["started"], **item} for item in run[tab]]
    return [[_cell(item[column]) for column in COLUMNS[tab]] for item in items]


def _existing_tabs(session) -> set[str]:
    return {s["properties"]["title"] for s in _call(session, "GET", "?fields=sheets.properties.title")["sheets"]}


def _add_tabs(session, tabs: list[str]) -> None:
    _call(session, "POST", ":batchUpdate", json={"requests": [
        {"addSheet": {"properties": {"title": tab, "gridProperties": {"frozenRowCount": 1}}}} for tab in tabs]})


def _known_runs(session, tab: str) -> set[str]:
    """run_ids already in a tab, plus the text "run_id" itself if the header row is there."""
    values = _call(session, "GET", f"/values/{tab}!A:A").get("values", [])
    return {str(row[0]) for row in values if row}


def _batches(rows: list[list]) -> list[list[list]]:
    """Split rows into requests without splitting a run: if an upload stops halfway, a run
    is then either complete in the tab or not there at all."""
    batches = []
    for _, group in groupby(rows, key=lambda row: row[0]):
        group = list(group)
        if not batches or len(batches[-1]) + len(group) > ROWS_PER_REQUEST:
            batches.append([])
        batches[-1] += group
    return batches


def push_runs(dry_run: bool = False) -> dict:
    """Add every local run the sheet does not have yet. Returns the number of rows added per tab."""
    session = get_session()
    existing = _existing_tabs(session)
    missing = [tab for tab in COLUMNS if tab not in existing]
    if missing and not dry_run:
        _add_tabs(session, missing)
    known = {tab: _known_runs(session, tab) if tab in existing else set() for tab in COLUMNS}
    rows = {tab: [] if "run_id" in known[tab] else [COLUMNS[tab]] for tab in COLUMNS}

    for run_dir in run_dirs():
        run_id = f"{run_dir.parent.name}/{run_dir.name}"
        if run_id in known["runs"]:
            continue
        run = parse_run(run_dir)
        if run is None:
            continue
        for tab in COLUMNS:
            if run_id not in known[tab]:
                rows[tab] += _rows(run, tab)

    if not dry_run:
        # "runs" goes last: if an upload stops halfway, the run still counts as missing next time
        for tab in ("crawl", "steps", "logs", "runs"):
            # OVERWRITE fills the empty rows below the data. INSERT_ROWS would insert new ones under the
            # frozen header, which Google then freezes too, until the tab can no longer be scrolled.
            for batch in _batches(rows[tab]):
                _call(session, "POST", f"/values/{tab}!A1:append",
                      params={"valueInputOption": "USER_ENTERED", "insertDataOption": "OVERWRITE"},
                      json={"values": batch})
    return {tab: len(values) for tab, values in rows.items()}


if __name__ == "__main__":
    if not is_configured():
        raise SystemExit("GOOGLE_SHEETS_ID or GOOGLE_SERVICE_ACCOUNT_FILE is missing in .env")
    print(push_runs(dry_run="--dry-run" in sys.argv))
