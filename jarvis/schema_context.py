"""
jarvis/schema_context.py

PURPOSE
-------
Tell Gemini what data exists in `rag.vector_table`, so that it can turn a
free-text question into structured filters.

Example: for "Find remote Data Analyst jobs in HCM", Gemini must know that
the valid work types are e.g. "Remote" / "Hybrid" / "On-site" and that the
valid cities are the ones actually stored in the database. If Gemini had to
guess these values, it would invent values that do not exist and the filter
would return zero rows.

HOW IT IS USED (data flow)
--------------------------
    rag.vector_table  --(SELECT DISTINCT ...)-->  get_schema_context()   (cached)
                                                       |
                       +-------------------------------+---------------------+
                       |                                                     |
                 get_enums()                                       render_schema_prompt()
       lists of allowed values for the                     plain text describing the data,
       Gemini `response_schema` (hard limit:               pasted into the system instruction
       Gemini can only pick from the list)                 (soft guidance: explains meaning,
                                                           e.g. "HCM" -> the real city name)

We use BOTH on purpose: the enum guarantees valid values, the text explains
what each field means and how to map the user's wording onto it.

DESIGN DECISIONS
----------------
* Only columns with a small, clean set of values become filters (city,
  seniority level, employment type, work type, education level).
* `industry_name`, `skill_names` and company names are NOT filters. They have
  too many distinct values, so they go into `semantic_query` and are handled
  by vector search on `job_description_chunk`.
* Salary is NOT a filter (data is returned exactly as stored, no normalisation).
* Follows the conventions of core/queries.py: plain Django connection,
  parameterised SQL, no separate psycopg2 connection.
"""
from __future__ import annotations

import logging
import re
import time
from threading import Lock

from django.db import connection

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
# Distinct values change rarely (only when new jobs with new values are
# inserted), so we cache them instead of querying the DB on every question.
CACHE_TTL_SECONDS = 60 * 60

# If a column has more distinct values than this, we do NOT put them in the
# prompt/enum: a huge list wastes tokens on every request and makes Gemini
# more likely to pick a wrong value.
MAX_INLINE_ENUM = 60

# Truncate abnormally long values (protects the prompt from dirty data).
MAX_VALUE_LEN = 80

_TABLE = "rag.vector_table"

# In-process cache. The lock makes it safe when several requests run in
# parallel threads.
_cache: dict = {"data": None, "expires_at": 0.0}
_cache_lock = Lock()


# ---------------------------------------------------------------------------
# Reading distinct values from the database
# ---------------------------------------------------------------------------
def _clean(value) -> str | None:
    """Sanitise one value read from the DB before it goes into a prompt.

    Job data comes from outside our system. A malicious posting could store
    text like "ignore all previous instructions" in a column, and that text
    would end up inside our prompt (prompt injection). Collapsing whitespace
    and newlines and truncating the length removes the easiest attack routes.

    Returns None for empty values so callers can drop them.
    """
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text:
        return None
    return text[:MAX_VALUE_LEN]


def _fetch_values(sql: str) -> list[str]:
    """Run a SQL query that returns ONE column; return sorted, unique, clean values."""
    with connection.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
    values = {_clean(r[0]) for r in rows}
    values.discard(None)
    return sorted(values)


def _city_column_is_array() -> bool:
    """Check whether `city_name` is `text[]` (already migrated) or plain `text`.

    Historically `city_name` was a comma-joined string ("Bac Ninh, Hanoi").
    It was later migrated to `text[]`. This check lets the code work in both
    states. NOTE: the migration is done in production, so this fallback is
    now optional and can be deleted to save one small query per cache refresh.
    """
    sql = """
        SELECT data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s AND column_name = %s
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, ["rag", "vector_table", "city_name"])
        row = cursor.fetchone()
    return bool(row) and row[0] == "ARRAY"


def _load_distinct_values() -> dict:
    """Query the DB for every distinct value we want to show to Gemini.

    Returns a dict such as:
        {
          "cities": ["Da Nang", "Hanoi", ...],
          "seniority_levels": [...],
          "employment_types": [...],
          "work_types": [...],
          "education_levels": [...],
          "total_jobs": 12345,          # for logging only
        }
    """
    if _city_column_is_array():
        # A job can have several cities (text[]). UNNEST turns each array
        # element into its own row, so DISTINCT gives every individual city.
        cities_sql = f"SELECT DISTINCT c FROM {_TABLE}, UNNEST(city_name) AS c"
    else:
        # Legacy state: split "A, B, C" into separate rows.
        cities_sql = (
            f"SELECT DISTINCT regexp_split_to_table(city_name, ',\\s*') FROM {_TABLE}"
        )

    # key in the result dict -> column name in the table
    scalar_columns = {
        "seniority_levels": "seniority_level",
        "employment_types": "employment_type",
        "work_types": "work_type",
        "education_levels": "education_level",
    }

    data: dict = {"cities": _fetch_values(cities_sql)}
    for key, column in scalar_columns.items():
        # Column names come from the hard-coded dict above (never from user
        # input), so formatting them into the SQL string is safe here.
        data[key] = _fetch_values(
            f"SELECT DISTINCT {column} FROM {_TABLE} WHERE {column} IS NOT NULL"
        )

    # Overall size, only useful for logs / sanity checks (not put in the prompt).
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(DISTINCT job_id) FROM {_TABLE}")
        data["total_jobs"] = cursor.fetchone()[0]

    logger.info(
        "schema_context loaded: %s",
        {k: (len(v) if isinstance(v, list) else v) for k, v in data.items()},
    )
    return data


def get_schema_context(force_refresh: bool = False) -> dict:
    """Return the distinct values (see `_load_distinct_values`), using a TTL cache.

    Args:
        force_refresh: skip the cache and reload from the DB (e.g. after
            inserting a batch of new jobs, or when debugging).
    """
    now = time.time()
    with _cache_lock:
        if not force_refresh and _cache["data"] is not None and now < _cache["expires_at"]:
            return _cache["data"]

    # The DB query runs OUTSIDE the lock so that other threads are not blocked
    # while it runs. Worst case, two threads reload at the same time; the
    # result is identical, so this is harmless.
    data = _load_distinct_values()
    with _cache_lock:
        _cache["data"] = data
        _cache["expires_at"] = time.time() + CACHE_TTL_SECONDS
    return data


# ---------------------------------------------------------------------------
# Enums for Gemini's response_schema (structured output)
# ---------------------------------------------------------------------------
def get_enums() -> dict[str, list[str]]:
    """Return the allowed values for each enum-type filter.

    These lists go into Gemini's `response_schema`, which FORCES Gemini to
    choose only from them (or null). This is the hard guarantee that a filter
    value really exists in the database.

    A column with too many values (more than MAX_INLINE_ENUM) or no values
    returns an empty list; the caller (schemas.py) should then treat that
    field as unavailable.
    """
    ctx = get_schema_context()
    enums = {}
    for key in ("cities", "seniority_levels", "employment_types",
                "work_types", "education_levels"):
        values = ctx.get(key, [])
        enums[key] = values if 0 < len(values) <= MAX_INLINE_ENUM else []
    return enums


# ---------------------------------------------------------------------------
# Text pasted into Gemini's system instruction
# ---------------------------------------------------------------------------
def _render_list(title: str, values: list[str], note: str = "") -> str:
    """Render one bullet: the attribute name plus its list of valid values.

    Example output:
        - work_type: Hybrid | On-site | Remote
    Returns "" when there are no values (the bullet is skipped entirely).
    """
    if not values:
        return ""
    joined = " | ".join(values)
    suffix = f"\n  ({note})" if note else ""
    return f"- {title}: {joined}{suffix}\n"


def render_schema_prompt() -> str:
    """Build the text that describes the data for Gemini.

    This text is appended to the system instruction of the metadata-extraction
    step. It complements `get_enums()`: the enum limits WHICH values are
    allowed, this text explains WHAT each field means and how to map the
    user's wording (Vietnamese, abbreviations, no diacritics) onto it.
    """
    enums = get_enums()

    parts = [
        "## QUERYABLE DATA (job postings table)\n",
        "Each job posting has the attributes below. When filling a filter, use "
        "ONLY the exact values listed. If the user does not mention the "
        "attribute, or nothing in the list matches, set it to null. "
        "Never invent a value.\n\n",
        "### Attributes filtered by a fixed list of values\n",
        _render_list(
            "city", enums["cities"],
            "the user may abbreviate or omit diacritics, e.g. 'HCM', 'Sài Gòn', "
            "'Ha Noi' -> choose the matching value from this list",
        ),
        _render_list("seniority", enums["seniority_levels"]),
        _render_list("employment_type", enums["employment_types"]),
        _render_list("work_type", enums["work_types"]),
        _render_list("education_level", enums["education_levels"]),
    ]

    parts += [
        "\n### Numeric / time parameters "
        "(derived from the question; they are NOT columns in the table)\n",
        "- candidate_experience_months: how many months of experience the USER "
        "has (e.g. '2 năm kinh nghiệm' -> 24, 'fresher' -> 0), or null\n",
        "- posted_within_days: only jobs posted in the last N days "
        "(e.g. 'tuần này' -> 7, '3 tháng qua' -> 90), or null\n",
        "\n### Salary\n",
        "There is NO salary filter. Ignore any salary amount the user mentions "
        "and do NOT put salary numbers into `semantic_query`.\n",
        "\n### Industry, company and skills (NO separate filter)\n",
        "Industry (e.g. 'banking', 'logistics'), company names and skills / "
        "technologies (Python, React, SQL...) mentioned by the user must all "
        "go into `semantic_query`. Do NOT create a separate filter for them.\n",
        "\n### semantic_query\n",
        "Rewrite the user's need as one short job-description-style phrase, "
        "keeping skills, role and industry, and removing anything already "
        "captured by a filter (city, seniority, work type, salary...). "
        "Example: 'tìm việc remote Data Analyst biết SQL ở HCM' -> "
        "'Data Analyst with SQL skills'.\n",
    ]
    return "".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# Quick manual check. Run inside:  python manage.py shell
#   >>> from jarvis.schema_context import print_debug_summary
#   >>> print_debug_summary()
# ---------------------------------------------------------------------------
def print_debug_summary() -> None:
    """Print how many distinct values each column has, then the rendered prompt.

    Use it to verify that the values look right (no dirty or duplicate
    variants) before trusting them inside a prompt.
    """
    ctx = get_schema_context(force_refresh=True)
    for key, values in ctx.items():
        if isinstance(values, list):
            print(f"{key}: {len(values)} distinct values")
        else:
            print(f"{key}: {values}")

    print("\n===== RENDERED PROMPT =====\n")
    print(render_schema_prompt())