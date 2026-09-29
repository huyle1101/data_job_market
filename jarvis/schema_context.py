"""
jarvis/schema_context.py

PURPOSE
-------
Tell Gemini what data exists in `rag.vector_table`, so that it can turn a
free-text question into a filled-in "form" (see `QueryMetadata` in schemas.py).

Example: for "Find remote Data Analyst jobs in HCM", Gemini must know that
the valid work types are e.g. "Remote" / "Hybrid" / "On-site" and that the
valid cities are the ones actually stored in the database. If Gemini had to
guess these values, it would invent values that do not exist and the filter
would return zero rows.

HOW IT IS USED (data flow)
--------------------------
    rag.vector_table  --(SELECT DISTINCT ...)-->  get_schema_context()   (cached)
                                                       |
             +-----------------------+-----------------+-------------------+
             |                       |                                     |
       get_enums()          render_schema_prompt()               get_skill_lookup()
  allowed values for the    plain text pasted into the      real skill names in the DB,
  Gemini `response_schema`  system instruction (explains    used by schemas.py AFTER
  (hard limit: Gemini can   what each field means and how   Gemini answers, to fix the
  only pick from the list)  to map the user's wording)      spelling of skill names

We use the enum AND the text on purpose: the enum guarantees valid values, the
text explains what each field means.

DESIGN DECISIONS
----------------
* Columns with a small, clean set of values (city, seniority level, employment
  type, work type, education level) are filters chosen from a fixed list.
* `job_titles` and `skill_names` are filters too, but they are FREE TEXT taken
  from the user's question. We do NOT paste the list of skills into the prompt
  (there are too many). Instead, after Gemini answers, Python checks each skill
  against the real skill names in the DB (`get_skill_lookup`) ignoring case and
  spaces, so "powerbi" becomes "Power BI".
* Industry and company names are NOT filters: they go into `semantic_queries`.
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

# Maximum number of items per free-text field, mentioned in the prompt.
# These MUST match MAX_JOB_TITLES / MAX_SKILL_NAMES / MAX_SEMANTIC_QUERIES in
# schemas.py (schema_context.py does not import schemas.py on purpose).
MAX_JOB_TITLES_HINT = 3
MAX_SKILL_NAMES_HINT = 5
MAX_SEMANTIC_QUERIES_HINT = 3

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


def normalize_skill(name: str) -> str:
    """Comparison key for a skill name: lower-case, without spaces/hyphens/underscores.

    "Power BI", "power bi" and "PowerBI" all become "powerbi".
    Symbols are kept on purpose, so "C", "C++" and "C#" stay different.
    """
    return re.sub(r"[\s\-_]+", "", str(name).casefold())


def _load_skill_lookup() -> tuple[dict[str, str], list[str]]:
    """Read every skill name in the DB and build {comparison key -> real name}.

    The value is the EXACT text stored in the `skill_names` array, so it can be
    used directly in a SQL condition. If two stored spellings collapse to the
    same key (e.g. "Power BI" and "PowerBI"), the one used by more jobs wins.

    This lookup is never pasted into a prompt, so the values are not cleaned.

    Returns:
        (lookup, collisions) where `collisions` lists the spellings that
        collapsed together, for example ["PowerBI | Power BI"]. It is only
        used for logging / manual checking of dirty data.
    """
    sql = f"""
        SELECT s, COUNT(DISTINCT job_id) AS n_jobs
        FROM {_TABLE}, UNNEST(skill_names) AS s
        WHERE s IS NOT NULL
        GROUP BY s
    """
    with connection.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()

    best: dict[str, tuple[str, int]] = {}
    variants: dict[str, list[str]] = {}
    for name, n_jobs in rows:
        if not str(name).strip():
            continue
        key = normalize_skill(name)
        variants.setdefault(key, []).append(name)
        if key not in best or n_jobs > best[key][1]:
            best[key] = (name, n_jobs)

    lookup = {key: name for key, (name, _) in best.items()}
    collisions = sorted(" | ".join(sorted(v)) for v in variants.values() if len(v) > 1)
    return lookup, collisions


def _load_distinct_values() -> dict:
    """Query the DB for every distinct value we want to show to Gemini.

    Returns a dict such as:
        {
          "cities": ["Da Nang", "Hanoi", ...],
          "seniority_levels": [...],
          "employment_types": [...],
          "work_types": [...],
          "education_levels": [...],
          "skill_lookup": {"powerbi": "Power BI", ...},   # not for the prompt
          "skill_collisions": [...],                      # logging only
          "total_jobs": 5579,                             # logging only
        }
    """
    # `city_name` is a text[] (a job can have several cities). UNNEST turns
    # each array element into its own row, so DISTINCT gives every city.
    cities_sql = f"SELECT DISTINCT c FROM {_TABLE}, UNNEST(city_name) AS c"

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

    data["skill_lookup"], data["skill_collisions"] = _load_skill_lookup()

    # Overall size, only useful for logs / sanity checks (not put in the prompt).
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(DISTINCT job_id) FROM {_TABLE}")
        data["total_jobs"] = cursor.fetchone()[0]

    logger.info(
        "schema_context loaded: %s",
        {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in data.items()},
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


def get_skill_lookup() -> dict[str, str]:
    """Return {normalize_skill(name) -> exact skill name stored in the DB}.

    Used by schemas.parse_query_metadata() to fix the spelling of the skills
    Gemini wrote, and to detect skills that do not exist in the data.
    """
    return get_schema_context().get("skill_lookup", {})


# ---------------------------------------------------------------------------
# Enums for Gemini's response_schema (structured output)
# ---------------------------------------------------------------------------
def get_enums() -> dict[str, list[str]]:
    """Return the allowed values for each enum-type filter.

    These lists go into Gemini's `response_schema`, which FORCES Gemini to
    choose only from them. This is the hard guarantee that a filter value
    really exists in the database.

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
    """Render one bullet: the field name plus its list of valid values.

    Example output:
        - work_types: Hybrid | On-site | Remote
    Returns "" when there are no values (the bullet is skipped entirely).
    """
    if not values:
        return ""
    joined = " | ".join(values)
    suffix = f"\n  ({note})" if note else ""
    return f"- {title}: {joined}{suffix}\n"


def render_schema_prompt() -> str:
    """Build the text that describes the data and the form for Gemini.

    This text is appended to the system instruction of the metadata-extraction
    step. It complements `get_enums()`: the enum limits WHICH values are
    allowed, this text explains WHAT each field means and how to map the
    user's wording (Vietnamese, abbreviations, no diacritics) onto it.
    """
    enums = get_enums()

    parts = [
        "## QUERYABLE DATA (job postings table)\n",
        "Fill in the form using ONLY what the user actually said. Leave a field "
        "as an empty list (or null for a number) when the user does not mention "
        "it. Never invent a value.\n\n",
        "### Fields with a fixed list of values\n",
        "Use ONLY the exact values listed. If nothing in the list matches, "
        "leave the field empty.\n",
        _render_list(
            "cities", enums["cities"],
            "the user may abbreviate or omit diacritics, e.g. 'HCM', 'Sài Gòn', "
            "'Ha Noi' -> choose the matching value from this list",
        ),
        _render_list("seniority_levels", enums["seniority_levels"]),
        _render_list("employment_types", enums["employment_types"]),
        _render_list("work_types", enums["work_types"]),
        _render_list("education_levels", enums["education_levels"]),
    ]

    parts += [
        "\n### Numeric / time parameters "
        "(derived from the question; they are NOT columns in the table)\n",
        "- candidate_experience_months: how many months of experience the USER "
        "has (e.g. '2 năm kinh nghiệm' -> 24, 'fresher' -> 0), or null\n",
        "- posted_within_days: only jobs posted in the last N days "
        "(e.g. 'tuần này' -> 7, '3 tháng qua' -> 90), or null\n",
        "\n### job_titles (free text, matched against the job title)\n",
        "Fill it only when the user names a clear position, e.g. 'Data Analyst' "
        "or 'kỹ sư dữ liệu'. Job titles in the data mix Vietnamese and English, "
        f"so write up to {MAX_JOB_TITLES_HINT} ways the same position may be "
        "written, in English and Vietnamese, e.g. "
        "[\"Data Analyst\", \"Phân tích dữ liệu\"]. A job matches if its title "
        "contains ANY of them.\n",
        "Leave it empty when the user only describes an area "
        "('việc liên quan đến dữ liệu') or compares several positions; put "
        "those into semantic_queries instead.\n",
        "\n### skill_names (free text, matched against the job's skill list)\n",
        "Tools, technologies and skills the job must require, in their standard "
        "name, e.g. 'Power BI', 'PyTorch', 'SQL', 'English'. A job matches only "
        f"if it has ALL of them (at most {MAX_SKILL_NAMES_HINT}). NEVER put a job "
        "title, an industry or a company name here.\n",
        "\n### Salary\n",
        "There is NO salary filter. Ignore any salary amount the user mentions "
        "and do NOT put salary numbers into `semantic_queries`.\n",
        "\n### semantic_queries (everything that has no field above)\n",
        "Anything in the question that has no field above goes here, so that no "
        "part of the question is lost: industry (banking, logistics...), company "
        "names, tasks or responsibilities, a work style, and so on.\n",
        "Rules:\n",
        "1. Write each item as one short sentence in the style of a job "
        "description (what the job does), NOT as a bare list of keywords.\n",
        "2. Keep the user's language and add the English equivalent of technical "
        "terms when useful (the data mixes both languages).\n",
        "3. Do NOT repeat what is already captured by another field (city, "
        "seniority, skills, job title, salary...).\n",
        "4. Leave it empty when the question is fully covered by the other "
        "fields (e.g. 'how many remote jobs in Da Nang').\n",
        f"5. If the user compares several groups (e.g. 'Data Analyst vs Data "
        f"Engineer'), write ONE sentence per group, at most "
        f"{MAX_SEMANTIC_QUERIES_HINT}, and leave job_titles empty. All other "
        "fields are shared by every group.\n",
        "\nExamples (values in [] are illustrative):\n",
        "- 'tìm việc Data Analyst biết SQL ở HCM' -> cities=[the HCM value], "
        "job_titles=['Data Analyst','Phân tích dữ liệu'], skill_names=['SQL'], "
        "semantic_queries=[]\n",
        "- 'việc remote ở ngân hàng cần Python' -> work_types=[the Remote value], "
        "skill_names=['Python'], "
        "semantic_queries=['Công việc trong lĩnh vực ngân hàng, tài chính']\n",
        "- 'việc làm dashboard báo cáo cho bộ phận kinh doanh' -> "
        "semantic_queries=['Xây dựng dashboard và báo cáo cho bộ phận kinh doanh']\n",
        "- 'so sánh kỹ năng Data Analyst và Data Engineer' -> "
        "semantic_queries=['Phân tích dữ liệu, xây dựng báo cáo (Data Analyst)', "
        "'Xây dựng data pipeline, ETL (Data Engineer)']\n",
    ]
    return "".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# Quick manual check. Run inside:  python manage.py shell
#   >>> from jarvis.schema_context import print_debug_summary
#   >>> print_debug_summary()
# ---------------------------------------------------------------------------
def print_debug_summary() -> None:
    """Print the distinct values of each column, the skill count, then the prompt.

    Use it to verify that the values look right (no dirty or duplicate
    variants such as "Hanoi" and "Ha Noi") before trusting them in a prompt.
    """
    ctx = get_schema_context(force_refresh=True)
    for key, values in ctx.items():
        if key == "skill_lookup":
            print(f"skills: {len(values)} distinct skill names")
        elif key == "skill_collisions":
            print(f"skill spellings that collapse together: {len(values)}")
            for item in values:
                print(f"    {item}")
        elif isinstance(values, list):
            print(f"{key}: {len(values)} distinct values -> {values}")
        else:
            print(f"{key}: {values}")

    print("\n===== RENDERED PROMPT =====\n")
    print(render_schema_prompt())