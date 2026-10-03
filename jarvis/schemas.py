"""
jarvis/schemas.py

Data structures shared by the Jarvis modules, and the "form" (QueryMetadata)
that Gemini fills in from the user's question.

How the form is used, for ONE question:

    enums  = load_enum_values()                        # schema_context.py, runs SQL
    lookup = load_skill_lookup()                       # schema_context.py, runs SQL
    schema = build_response_schema(enums)              # this file, no SQL
    ... call Gemini with `schema`; it returns `raw` (JSON) ...
    form   = parse_query_metadata(raw, enums, lookup)  # this file, no SQL

The lists this file needs (`enums`, `lookup`) are passed in as arguments, so
the SQL runs once per question, in the caller, and this file is easy to test.
"""
import json
import logging
import math
from dataclasses import asdict, dataclass, field
from typing import Any

from .schema_context import add_skill_to_form, move_unmatched_to_semantic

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
# The form that Gemini fills in
# ---------------------------------------------------------------------------
# Maximum number of items Gemini may write in these two lists.
# prompts.py imports them, so the prompt text and this file always agree.
# (skill_names has NO limit.)
MAX_JOB_TITLES = 3
MAX_SEMANTIC_QUERIES = 3


@dataclass(slots=True)
class QueryMetadata:
    """The form Gemini fills in. A field the user did not mention stays empty.

    1. Fields chosen from a fixed list. Their names are the database column
       names, and the allowed values come from load_enum_values():
           city_name, seniority_level, employment_type, work_type, education_level
       Example: work_type = ["Remote"]

    2. Numbers derived from the question (NOT database columns).
       Each is 0 or more, or None when the user did not say:
           candidate_experience_months  months of experience the USER has
                                        ("2 năm kinh nghiệm" -> 24, "fresher" -> 0)
           posted_within_days           only jobs posted in the last N days
                                        ("tuần này" -> 7)

    2b. A yes/no flag derived from the question (NOT a database column):
           include_expired   True  = also count postings whose due date has
                                     passed (market statistics: salary level,
                                     number of postings, trends)
                             False = only postings that are still open
                                     (finding jobs, skills employers want now)
                             Default False.
    
    2c. A yes/no flag derived from the question (NOT a database column):
        needs_market_data  True  = search the job database (default)
                            False = the question has nothing to do
                                    with job data at all

    2d. A yes/no flag derived from the question (NOT a database column):
        wants_job_list     True  = the user wants to find, see or apply to
                                   specific jobs or companies, so the list
                                   of matching postings is shown under the
                                   answer
                            False = numbers, comparisons, skills, trends or
                                    advice (default): no list is shown

    3. Free text:
           job_titles        up to MAX_JOB_TITLES ways to write the position
                             e.g. ["Data Analyst", "Phân tích dữ liệu"]
           skill_names       GROUPS of database spellings, one group per skill
                             e.g. [["My SQL", "MySQL"], ["Python"]]
                             Gemini writes plain names (["mysql", "python"]);
                             parse_query_metadata() converts them into groups.
           semantic_queries  up to MAX_SEMANTIC_QUERIES sentences, one per
                             compared group, written like a job description

    4. Filled by Python only (Gemini never writes it):
           unmatched_skills  skills that are NOT in the database, e.g. ["K8s"].
                             They are also added to semantic_queries; this
                             list stays as a note, so the final answer can say
                             the skill filter was only approximate.
    """

    # 1. fixed-list fields (same names as the database columns)
    city_name: list[str] = field(default_factory=list)
    seniority_level: list[str] = field(default_factory=list)
    employment_type: list[str] = field(default_factory=list)
    work_type: list[str] = field(default_factory=list)
    education_level: list[str] = field(default_factory=list)

    # 2. numbers
    candidate_experience_months: float | None = None
    posted_within_days: float | None = None

    # 2b. yes/no flag
    include_expired: bool = False
    
    # 2c. yes/no flag
    needs_market_data: bool = True

    # 2d. yes/no flag
    wants_job_list: bool = False

    # 3. free text
    job_titles: list[str] = field(default_factory=list)
    skill_names: list[list[str]] = field(default_factory=list)  # groups, see above
    semantic_queries: list[str] = field(default_factory=list)

    # 4. filled by Python only
    unmatched_skills: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Small helpers used by parse_query_metadata()
# ---------------------------------------------------------------------------
def _load_json(raw: Any) -> dict:
    """Turn Gemini's output into a dict, or raise ValueError.

    Input : a dict, or a JSON text.
    Output: a dict.

    Examples:
        _load_json({"work_type": ["Remote"]})       -> {"work_type": ["Remote"]}
        _load_json('{"work_type": ["Remote"]}')     -> {"work_type": ["Remote"]}
        _load_json("not json")                      -> raises ValueError
        _load_json(42)                              -> raises ValueError
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"Gemini output is not valid JSON: {error}") from error
    if not isinstance(raw, dict):
        raise ValueError("Gemini output must be a JSON object")
    return raw


def _as_list(value: Any) -> list:
    """Return the value if it is a list, otherwise an empty list.

    Examples:
        _as_list(["a", "b"])  -> ["a", "b"]
        _as_list(None)        -> []
        _as_list("a")         -> []
    """
    if isinstance(value, list):
        return value
    return []


def _clean_text_list(values: Any, max_items: int | None = None) -> list[str]:
    """Clean a list of texts: strip spaces, drop empty and repeated items, cap the size.

    Input : values    - the list from Gemini (anything else gives [])
            max_items - keep at most this many items (None = no limit)
    Output: a clean list of strings.

    Examples:
        _clean_text_list(["Data Analyst", "", "data analyst", "Phân tích dữ liệu"])
            -> ["Data Analyst", "Phân tích dữ liệu"]
        _clean_text_list(["a", "b", "c", "d"], max_items=3)
            -> ["a", "b", "c"]
        _clean_text_list(["  SQL  ", 5, None])
            -> ["SQL"]
    """
    result = []
    seen = []  # lower-case versions of the items already added
    for value in _as_list(values):
        if not isinstance(value, str):
            continue
        text = value.strip()
        if text == "":
            continue
        if text.lower() in seen:
            continue
        seen.append(text.lower())
        result.append(text)
        if max_items is not None and len(result) == max_items:
            break
    return result


def _clean_number(value: Any) -> float | int | None:
    """Return a number that is 0 or more, otherwise None.

    Examples:
        _clean_number(24)     -> 24
        _clean_number(0)      -> 0       ("fresher": 0 months is valid)
        _clean_number(18.5)   -> 18.5    (it does not have to be a whole number)
        _clean_number("12")   -> 12
        _clean_number(-3)     -> None    (negative)
        _clean_number("abc")  -> None    (not a number)
        _clean_number(True)   -> None    (True is not a number here)
        _clean_number(None)   -> None
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    # isfinite() also rejects "nan" and "inf".
    if not math.isfinite(number) or number < 0:
        return None
    if number.is_integer():
        return int(number)  # 24.0 -> 24
    return number


# ---------------------------------------------------------------------------
# Step 1: the JSON schema sent to Gemini
# ---------------------------------------------------------------------------
def build_response_schema(enums: list) -> dict:
    """Build the JSON schema that forces Gemini's answer to have the form's shape.

    Input : enums - the result of load_enum_values(), a list of
                    (column, values) pairs, e.g.
                    [("work_type", ["Hybrid", "On-site", "Remote"]), ...]
    Output: a dict describing the JSON Gemini must return.

    For every enum column the schema lists the allowed values, so Gemini can
    only choose real database values. A column with no values is left out.

    Example (shortened) of the output:
        {
          "type": "object",
          "properties": {
            "work_type": {"type": "array",
                          "items": {"type": "string", "enum": ["Hybrid", "On-site", "Remote"]}, ...},
            "candidate_experience_months": {"type": "number", "nullable": True, ...},
            "include_expired": {"type": "boolean", ...},
            "job_titles": {"type": "array", "items": {"type": "string"}, "maxItems": 3, ...},
            "skill_names": {"type": "array", "items": {"type": "string"}, ...},
            "semantic_queries": {"type": "array", "items": {"type": "string"}, "maxItems": 3, ...},
          },
          "required": [every property name],
        }

    `unmatched_skills` is NOT in the schema: only Python fills it.

    NOTE: written in the common JSON-schema style (lower-case types). It may
    need small changes to match the Gemini library used in client.py.
    """
    properties = {}

    # Fixed-list fields: one property per column, with an "enum" of real values.
    for column, values in enums:
        if len(values) == 0:
            continue  # an empty enum is not valid, so leave the column out
        properties[column] = {
            "type": "array",
            "items": {"type": "string", "enum": values},
            "description": f"Values of {column} the user asks for. Empty list if not mentioned.",
        }

    # Numbers: 0 or more, or null when the user did not say.
    properties["candidate_experience_months"] = {
        "type": "number",
        "nullable": True,
        "description": "Months of experience the USER has (2 years = 24, fresher = 0), or null.",
    }
    properties["posted_within_days"] = {
        "type": "number",
        "nullable": True,
        "description": "Only jobs posted in the last N days, or null.",
    }

    # Yes/no flag: should postings that already closed be counted?
    properties["include_expired"] = {
        "type": "boolean",
        "description": (
            "true when the question measures or describes the market as a whole "
            "(salary level, number of postings, comparisons, trends over time), "
            "where closed postings still count. false (the default) when it is "
            "about current opportunities or requirements the user can act on "
            "now, such as finding jobs or what employers ask for at the moment."
        ),
    }
    
    
    # Yes/no flag: should the job database be searched at all?
    properties["needs_market_data"] = {
        "type": "boolean",
        "description": (
            "true (default) when the question can be answered, fully or "
            "partly, with job market data. false only when the question "
            "has nothing to do with the job data at all."
        ),
    }

    # Yes/no flag: should the matching job postings be listed under the answer?
    properties["wants_job_list"] = {
        "type": "boolean",
        "description": (
            "true only when the user wants to find, see or apply to specific "
            "jobs or companies. false (the default) when the user wants "
            "numbers, comparisons, skills, trends or advice."
        ),
    }

    # Free text lists.
    properties["job_titles"] = {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": MAX_JOB_TITLES,
        "description": (
            "Only when the user names a clear position: ways it may be written "
            "(English and Vietnamese)."
        ),
    }
    properties["skill_names"] = {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Tools, technologies and skills the job must require. "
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
# Step 2: checking Gemini's answer and building the form
# ---------------------------------------------------------------------------
def parse_query_metadata(raw: Any, enums: list, skill_lookup: dict) -> QueryMetadata:
    """Check Gemini's output and build the form (QueryMetadata).

    Input : raw          - Gemini's answer: a dict or a JSON text
            enums        - the result of load_enum_values()
            skill_lookup - the result of load_skill_lookup()
    Output: a QueryMetadata.
    Raises: ValueError if `raw` is not a JSON object at all. The caller decides
            what to do (for example, tell the user the system is busy).

    Example:
        raw = {
            "work_type": ["Remote", "Moon Base"],
            "candidate_experience_months": 24,
            "include_expired": True,
            "job_titles": ["Data Analyst", "data analyst", "Phân tích dữ liệu"],
            "skill_names": ["mysql", "K8s"],
            "semantic_queries": ["Công việc trong lĩnh vực ngân hàng"],
        }
        enums        = [("work_type", ["Hybrid", "On-site", "Remote"]), ...]
        skill_lookup = {"mysql": ["My SQL", "MySQL"], ...}

        form.work_type                   -> ["Remote"]   ("Moon Base" is not in the list, dropped)
        form.candidate_experience_months -> 24
        form.include_expired             -> True
        form.job_titles                  -> ["Data Analyst", "Phân tích dữ liệu"]
        form.skill_names                 -> [["My SQL", "MySQL"]]
        form.unmatched_skills            -> ["K8s"]
        form.semantic_queries            -> ["Công việc trong lĩnh vực ngân hàng (K8s)"]
    """
    data = _load_json(raw)
    form = QueryMetadata()

    # 1. Fixed-list fields: keep only values that are in the database list.
    #    e.g. Gemini wrote ["Remote", "Moon Base"], allowed ["Hybrid", "On-site", "Remote"]
    #         -> ["Remote"]
    for column, allowed_values in enums:
        picked = []
        for value in _as_list(data.get(column)):
            if value not in allowed_values:
                logger.warning("Dropped %r: not a valid value of %s", value, column)
            elif value not in picked:
                picked.append(value)
        setattr(form, column, picked)  # e.g. form.work_type = ["Remote"]

    # 2. Numbers: 0 or more, otherwise None.
    form.candidate_experience_months = _clean_number(data.get("candidate_experience_months"))
    form.posted_within_days = _clean_number(data.get("posted_within_days"))

    # 2b. Flag: only a real JSON `true` turns it on. "true", 1, None -> False.
    form.include_expired = data.get("include_expired") is True
    
    
    # 2c. Flag: only a real JSON `false` turns the search off. Anything else
    # (missing, null, "false" as text) keeps the search on, because running
    # a query we did not need costs little, while skipping one we needed
    # makes Gemini answer about the market without any numbers.
    form.needs_market_data = data.get("needs_market_data") is not False

    # 2d. Flag: the opposite default. Only a real JSON `true` shows the job
    # list; missing, null or "true" as text keeps it hidden.
    form.wants_job_list = data.get("wants_job_list") is True

    # 3. Job titles: clean, at most MAX_JOB_TITLES.
    form.job_titles = _clean_text_list(data.get("job_titles"), MAX_JOB_TITLES)

    # 4. Semantic queries: clean, at most MAX_SEMANTIC_QUERIES.
    #    This is done BEFORE the skills below, so the text added for unknown
    #    skills is never cut off by the size limit.
    form.semantic_queries = _clean_text_list(
        data.get("semantic_queries"), MAX_SEMANTIC_QUERIES
    )

    # 5. Skills: no size limit.
    #    Each skill goes into form.skill_names (found in the database) or
    #    form.unmatched_skills (not found). Then the unmatched ones are
    #    added to form.semantic_queries.
    for skill in _clean_text_list(data.get("skill_names")):
        add_skill_to_form(skill, skill_lookup, form)
    move_unmatched_to_semantic(form)

    return form