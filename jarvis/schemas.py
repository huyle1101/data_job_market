import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ToolResult:
    name: str
    filters: dict[str, Any]
    data: Any
    sources: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class JarvisResponse:
    answer: str
    sources: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# The "form" that Gemini fills in from the user's question
# ---------------------------------------------------------------------------
# Maximum number of items per free-text field. MUST match the *_HINT constants
# in schema_context.py (that file does not import this one, on purpose).
MAX_JOB_TITLES = 3
MAX_SKILL_NAMES = 5
MAX_SEMANTIC_QUERIES = 3

MAX_SHORT_TEXT_LEN = 100      # one job title / one skill name
MAX_QUERY_LEN = 300           # one semantic query
MAX_EXPERIENCE_MONTHS = 600   # 50 years, anything above is treated as 600
MAX_POSTED_DAYS = 3650        # 10 years, anything above is treated as 3650


@dataclass(slots=True)
class QueryMetadata:
    """The form Gemini fills in. A field the user did not mention stays empty.

    Filters chosen from a fixed list (values come from the DB):
        cities, seniority_levels, employment_types, work_types, education_levels
    Parameters derived from the question (NOT columns):
        candidate_experience_months -> min_months_of_experience <= N
        posted_within_days          -> posted_date >= today - N days
    Free text:
        job_titles       -> full text search on `title`, a job matches if ANY matches
        skill_names      -> the job's `skill_names` array must contain ALL of them
        semantic_queries -> one vector-search group per item (comparison questions
                            use several); all other fields are shared by every group
    Filled by Python, NOT by Gemini:
        unmatched_skills -> skills Gemini wrote that do not exist in the DB. They
                            were already merged into `semantic_queries`; kept here
                            so the final answer can say the skill filter was not exact.
    """
    cities: list[str] = field(default_factory=list)
    seniority_levels: list[str] = field(default_factory=list)
    employment_types: list[str] = field(default_factory=list)
    work_types: list[str] = field(default_factory=list)
    education_levels: list[str] = field(default_factory=list)
    candidate_experience_months: int | None = None
    posted_within_days: int | None = None
    job_titles: list[str] = field(default_factory=list)
    skill_names: list[str] = field(default_factory=list)
    semantic_queries: list[str] = field(default_factory=list)
    unmatched_skills: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Description of each fixed-list field, shown to Gemini inside the response schema.
_ENUM_FIELD_DESCRIPTIONS = {
    "cities": "Cities the user wants to work in. Use only the listed values.",
    "seniority_levels": "Seniority levels the user asks for. Use only the listed values.",
    "employment_types": "Employment types the user asks for. Use only the listed values.",
    "work_types": "Work arrangement (remote, hybrid...). Use only the listed values.",
    "education_levels": "Education levels the user asks for. Use only the listed values.",
}


def build_response_schema() -> dict[str, Any]:
    """Build the JSON schema that forces Gemini's answer to have the form's shape.

    Fixed-list fields get an `enum`, so Gemini can only choose real DB values.
    A fixed-list field whose column has no values (or more than
    MAX_INLINE_ENUM values) is left out of the schema entirely.

    NOTE: written in the lower-case OpenAPI style. It may need small changes to
    match the Gemini SDK used in client.py (to be checked when that file is read).
    """
    # Imported here (not at the top) so that importing schemas.py does not
    # require Django to be configured.
    from .schema_context import get_enums

    enums = get_enums()
    properties: dict[str, Any] = {}

    for key, description in _ENUM_FIELD_DESCRIPTIONS.items():
        values = enums.get(key) or []
        if values:
            properties[key] = {
                "type": "array",
                "items": {"type": "string", "enum": values},
                "description": description,
            }

    properties["candidate_experience_months"] = {
        "type": "integer",
        "nullable": True,
        "description": "Months of experience the USER has (2 years = 24, fresher = 0), or null.",
    }
    properties["posted_within_days"] = {
        "type": "integer",
        "nullable": True,
        "description": "Only jobs posted in the last N days, or null.",
    }
    properties["job_titles"] = {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": MAX_JOB_TITLES,
        "description": (
            "Only when the user names a clear position: up to "
            f"{MAX_JOB_TITLES} ways it may be written (English and Vietnamese)."
        ),
    }
    properties["skill_names"] = {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": MAX_SKILL_NAMES,
        "description": (
            "Tools, technologies and skills the job must require, standard names. "
            "Never job titles, industries or companies."
        ),
    }
    properties["semantic_queries"] = {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": MAX_SEMANTIC_QUERIES,
        "description": (
            "Everything in the question that has no other field, as short "
            "job-description-style sentences. One item per compared group."
        ),
    }

    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
    }


# ---------------------------------------------------------------------------
# Checking Gemini's answer (do not trust it blindly)
# ---------------------------------------------------------------------------
def _as_dict(raw: Any) -> dict[str, Any]:
    """Turn Gemini's output (dict or JSON text) into a dict, or raise ValueError."""
    if isinstance(raw, str):
        text = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Gemini output is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Gemini output must be a JSON object, got {type(raw).__name__}")
    return raw


def _as_list(value: Any) -> list[Any]:
    """Accept a list, a single string or None; always return a list."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        return [value]
    return []


def _clean_text_list(value: Any, max_items: int, max_len: int) -> list[str]:
    """Strip, collapse whitespace, cut long text, drop empty/duplicate items, cap the count."""
    result: list[str] = []
    seen: set[str] = set()
    for item in _as_list(value):
        if not isinstance(item, str):
            continue
        text = re.sub(r"\s+", " ", item).strip()[:max_len]
        if not text or text.casefold() in seen:
            continue
        seen.add(text.casefold())
        result.append(text)
        if len(result) == max_items:
            break
    return result


def _pick_allowed(value: Any, allowed: list[str], field_name: str) -> list[str]:
    """Keep only values that really exist in the DB (ignoring case); fix their spelling."""
    if not allowed:  # field not available (no values, or too many)
        return []
    by_key = {a.casefold(): a for a in allowed}
    picked: list[str] = []
    for item in _as_list(value):
        canonical = by_key.get(str(item).strip().casefold())
        if canonical is None:
            logger.warning("Dropped unknown %s value from Gemini: %r", field_name, item)
        elif canonical not in picked:
            picked.append(canonical)
    return picked


def _clean_int(value: Any, minimum: int, maximum: int) -> int | None:
    """Return an int within [minimum, maximum], None if missing/invalid/too small."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    if number < minimum:
        return None
    return min(number, maximum)


def _merge_unmatched_skills(queries: list[str], unmatched: list[str]) -> list[str]:
    """Move skills that do not exist in the DB into the semantic queries.

    The skill is added to EVERY query, because a condition the user stated
    applies to all compared groups. If there is no query yet, one is created.
    """
    if not unmatched:
        return queries
    skills_text = ", ".join(unmatched)
    if not queries:
        return [f"yêu cầu kỹ năng {skills_text}"[:MAX_QUERY_LEN]]
    return [f"{q} ({skills_text})"[:MAX_QUERY_LEN] for q in queries]


def parse_query_metadata(raw: Any) -> QueryMetadata:
    """Validate Gemini's output and return a clean QueryMetadata.

    Even with a response schema, we re-check everything (second line of defence):
      * fixed-list fields keep only values that exist in the DB
      * numbers are clamped to a sane range
      * free-text lists are trimmed and capped
      * every skill is matched to the real skill name in the DB, ignoring case
        and spaces ("powerbi" -> "Power BI"); a skill that does not exist is not
        dropped but moved into `semantic_queries` and listed in `unmatched_skills`

    Raises:
        ValueError: if `raw` is not a JSON object at all (the caller decides what
            to do, e.g. answer "system busy" instead of guessing).
    """
    from .schema_context import get_enums, get_skill_lookup, normalize_skill

    data = _as_dict(raw)
    enums = get_enums()
    meta = QueryMetadata()

    meta.cities = _pick_allowed(data.get("cities"), enums["cities"], "cities")
    meta.seniority_levels = _pick_allowed(
        data.get("seniority_levels"), enums["seniority_levels"], "seniority_levels")
    meta.employment_types = _pick_allowed(
        data.get("employment_types"), enums["employment_types"], "employment_types")
    meta.work_types = _pick_allowed(
        data.get("work_types"), enums["work_types"], "work_types")
    meta.education_levels = _pick_allowed(
        data.get("education_levels"), enums["education_levels"], "education_levels")

    meta.candidate_experience_months = _clean_int(
        data.get("candidate_experience_months"), 0, MAX_EXPERIENCE_MONTHS)
    meta.posted_within_days = _clean_int(
        data.get("posted_within_days"), 1, MAX_POSTED_DAYS)

    meta.job_titles = _clean_text_list(
        data.get("job_titles"), MAX_JOB_TITLES, MAX_SHORT_TEXT_LEN)

    lookup = get_skill_lookup()
    for skill in _clean_text_list(data.get("skill_names"), MAX_SKILL_NAMES, MAX_SHORT_TEXT_LEN):
        real_name = lookup.get(normalize_skill(skill))
        if real_name is None:
            meta.unmatched_skills.append(skill)
        elif real_name not in meta.skill_names:
            meta.skill_names.append(real_name)

    queries = _clean_text_list(
        data.get("semantic_queries"), MAX_SEMANTIC_QUERIES, MAX_QUERY_LEN)
    meta.semantic_queries = _merge_unmatched_skills(queries, meta.unmatched_skills)

    return meta