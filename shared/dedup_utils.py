"""Remember which links were already scraped, in the DB table staging.visited_links.

The table holds every scraped link, also the ones the pipeline later filters out, so
staging.stg_jobs cannot replace it. Each crawler reads its links once at the start and
writes a link to the DB as soon as it is scraped.

If the DB cannot be reached at the start, the crawler stops: without the list it would
scrape everything again. If the DB is lost later, the crawler goes on, and links that
could not be written are retried with the next ones and once more at the end.

Columns: platform, link, visited_at (empty for links from before 2026-12-15);
primary key (platform, link).
"""
import asyncio
import atexit
import logging
import os
import time
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import execute_values

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

TABLE = "staging.visited_links"
RETRY_AFTER_SECONDS = 60  # after a failed write, so that a lost DB does not slow down every link

_platform: str = ""
_visited: set[str] = set()
_pending: list[str] = []  # scraped, but not in the DB yet
_retry_at: float = 0.0
_lock = asyncio.Lock()
_log = logging.getLogger("crawling")


def connect():
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=os.getenv("PG_PORT"),
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        connect_timeout=10,
    )


def normalize(link) -> str:
    """One form per link: ids may come as numbers, Facebook links with or without the last slash."""
    return "" if link is None else str(link).strip().rstrip("/")


def insert_links(cur, rows: list[tuple]) -> None:
    """rows: (platform, link, visited_at)"""
    execute_values(
        cur,
        f"INSERT INTO {TABLE} (platform, link, visited_at) VALUES %s ON CONFLICT DO NOTHING",
        rows,
        template="(%s, %s, %s::timestamptz)",
        page_size=1000,
    )


def _read_links(platform: str) -> set[str]:
    conn = connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(f"SELECT link FROM {TABLE} WHERE platform = %s", (platform,))
            return {row[0] for row in cur}
    finally:
        conn.close()


def _write_links(platform: str, links: list[str]) -> None:
    conn = connect()
    try:
        with conn, conn.cursor() as cur:
            insert_links(cur, [(platform, link, "now") for link in links])
    finally:
        conn.close()


async def init_dedup(platform: str) -> int:
    """Load the platform's visited links from the DB and return how many there are."""
    global _platform, _visited, _log
    _platform = platform
    _log = logging.getLogger(f"crawling.{platform}")  # the crawler's own log file
    try:
        _visited = await asyncio.to_thread(_read_links, platform)
    except psycopg2.errors.UndefinedTable:
        _log.error(f"Stopped: table {TABLE} does not exist")
        raise
    except psycopg2.Error as e:
        _log.error(f"Stopped: cannot read visited links from the DB, run the crawler through the script in ops/. {e}")
        raise
    return len(_visited)


async def is_visited(link) -> bool:
    return normalize(link) in _visited


async def mark_visited(link) -> None:
    global _retry_at
    link = normalize(link)
    async with _lock:
        if not link or link in _visited:
            return
        _visited.add(link)
        _pending.append(link)
        if time.monotonic() < _retry_at:
            return
        try:
            await asyncio.to_thread(_write_links, _platform, list(_pending))
            _pending.clear()
        except psycopg2.Error as e:
            _retry_at = time.monotonic() + RETRY_AFTER_SECONDS
            _log.warning(f"{len(_pending)} visited links not written to the DB yet, will retry: {e}")


@atexit.register
def _write_pending() -> None:
    """Last try when the crawler exits."""
    if not _pending:
        return
    try:
        _write_links(_platform, _pending)
        _log.info(f"Wrote the last {len(_pending)} visited links to the DB")
        _pending.clear()
    except psycopg2.Error as e:
        _log.error(f"{len(_pending)} visited links were not written to the DB and may be scraped again: {e}")
