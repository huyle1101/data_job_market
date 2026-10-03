"""
jarvis/semantic_queries.py

Runs the form (QueryMetadata) against rag.vector_table and returns summary
numbers for the augmented prompt. It reads ONLY rag.vector_table.

rag.vector_table has one row per CHUNK of a job description. Every column
except job_description_chunk, chunk_index, id and embedding is the same in all
chunks of a job (checked: 0 inconsistent jobs). So:
  - filters on job columns can be applied to chunks directly;
  - the vector step keeps, for each job, its most similar chunk;
  - everything is counted per job_id, never per chunk.

How it works for ONE question:

    form    = parse_query_metadata(...)                        # schemas.py
    vectors = embed_texts(form.semantic_queries)               # client.py
    result  = run_form_query(form, vectors)                    # this file

Each group is one SQL query. A group is one semantic query (a compared group
such as "Data Analyst" vs "Data Engineer"), or the single group of the whole
form when there are no semantic queries.
"""
import json
import logging
from typing import TYPE_CHECKING, Any

from django.db import connection

if TYPE_CHECKING:
    from .schemas import QueryMetadata

logger = logging.getLogger(__name__)

RAG_TABLE = "rag.vector_table"

# A job is "related" to a semantic query when its best chunk scores at least
# this much (1 = same meaning, 0 = unrelated). TEMPORARY: tune it with real
# questions through debug_similarity() below.
SIMILARITY_THRESHOLD = 0.75

# Job titles are matched with full text search. Set to False if the database
# does not have the `unaccent` extension (CREATE EXTENSION unaccent).
FTS_USE_UNACCENT = True

# Schema-qualified name of the unaccent function. Django's connection searches
# schema `main` only, while the extension is installed in schema `rag`, so a
# bare `unaccent(...)` is not found. Change the schema here if it lives elsewhere.
UNACCENT_FUNCTION = "rag.unaccent"

DEFAULT_JOB_LIMIT = 10
DEFAULT_SKILL_LIMIT = 10


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
class _Params:
    """Collects query parameters and hands out named placeholders.

    Example:
        params = _Params()
        params.add(["Hanoi"])   -> "%(p0)s"
        params.add(24)          -> "%(p1)s"
        params.values           -> {"p0": ["Hanoi"], "p1": 24}
    """

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def add(self, value: Any) -> str:
        name = f"p{len(self.values)}"
        self.values[name] = value
        return f"%({name})s"


def _vector_literal(vector: list[float]) -> str:
    """Write a vector the way pgvector reads it.

    Example: [0.1, -0.25, 0.5] -> "[0.1,-0.25,0.5]"
    """
    return "[" + ",".join(f"{float(x):.7g}" for x in vector) + "]"


def _as_json(value: Any) -> Any:
    """The database driver may give JSON as text or already parsed."""
    if isinstance(value, (str, bytes)):
        return json.loads(value)
    return value


# ---------------------------------------------------------------------------
# Step 1: the WHERE conditions built from the form
# ---------------------------------------------------------------------------
def _build_conditions(form: "QueryMetadata", params: _Params) -> list[str]:
    """Turn the form's filled fields into SQL conditions (joined with AND).

    Input : form   - the QueryMetadata
            params - collects the values; the SQL only holds placeholders
    Output: a list of SQL condition texts. An empty form gives [].

    Example: form.city_name=["Hanoi"], form.skill_names=[["My SQL","MySQL"]] gives
        ["t.city_name && %(p0)s::text[]",
         "t.skill_names && %(p1)s::text[]",
         "(t.due_date IS NULL OR t.due_date >= CURRENT_DATE)"]
    """
    conditions: list[str] = []

    # City: a job may be in several cities; match if ANY of them is wanted.
    if form.city_name:
        conditions.append(f"t.city_name && {params.add(form.city_name)}::text[]")

    # Seniority and employment type.
    # Internship rule: 'Intern' (seniority) and 'Internship' (employment type)
    # are two labels a job may have either of, so when both are asked for
    # they are joined with OR. Every other case is AND.
    seniority = form.seniority_level
    employment = form.employment_type
    if "Intern" in seniority and "Internship" in employment:
        conditions.append(
            f"(t.seniority_level = ANY({params.add(seniority)}::text[]) "
            f"OR t.employment_type = ANY({params.add(employment)}::text[]))"
        )
    else:
        if seniority:
            conditions.append(
                f"t.seniority_level = ANY({params.add(seniority)}::text[])"
            )
        if employment:
            conditions.append(
                f"t.employment_type = ANY({params.add(employment)}::text[])"
            )

    if form.work_type:
        conditions.append(f"t.work_type = ANY({params.add(form.work_type)}::text[])")

    if form.education_level:
        conditions.append(
            f"t.education_level = ANY({params.add(form.education_level)}::text[])"
        )

    # Experience the USER has: keep jobs that ask for at most that much.
    # A job that states no experience at all is kept.
    if form.candidate_experience_months is not None:
        months = params.add(form.candidate_experience_months)
        required = "COALESCE(t.min_months_of_experience, t.max_months_of_experience)"
        conditions.append(f"({required} IS NULL OR {required} <= {months})")

    # Posted in the last N days.
    if form.posted_within_days is not None:
        days = params.add(form.posted_within_days)
        conditions.append(f"t.posted_date >= CURRENT_DATE - {days} * INTERVAL '1 day'")

    # Job titles: a job matches if its title contains ALL the words of ANY of
    # the written ways (plainto_tsquery joins the words with AND).
    if form.job_titles:
        matches = []
        for title in form.job_titles:
            placeholder = f"{params.add(title)}::text"
            if FTS_USE_UNACCENT:
                matches.append(
                    f"to_tsvector('simple', {UNACCENT_FUNCTION}(t.title)) "
                    f"@@ plainto_tsquery('simple', {UNACCENT_FUNCTION}({placeholder}))"
                )
            else:
                matches.append(
                    "to_tsvector('simple', t.title) "
                    f"@@ plainto_tsquery('simple', {placeholder})"
                )
        conditions.append("(" + " OR ".join(matches) + ")")

    # Skills: one group per skill. The job needs ALL the groups, and within a
    # group ANY spelling of that skill, e.g. [["My SQL","MySQL"],["Python"]].
    for group in form.skill_names:
        if group:
            conditions.append(f"t.skill_names && {params.add(group)}::text[]")

    # Closed postings are left out unless the question is a market statistic.
    if not form.include_expired:
        conditions.append("(t.due_date IS NULL OR t.due_date >= CURRENT_DATE)")

    return conditions


# ---------------------------------------------------------------------------
# Step 2: one group = one SQL query
# ---------------------------------------------------------------------------
def _run_group(
    form: "QueryMetadata",
    vector: list[float] | None,
    threshold: float,
    job_limit: int,
    skill_limit: int,
) -> dict:
    """Run ONE group and return its numbers.

    Input : form        - the QueryMetadata (all its filters apply)
            vector      - the embedding of this group's semantic query,
                          or None when the group has no semantic query
            threshold   - minimum similarity, used only when vector is given
            job_limit   - how many jobs to return in the list
            skill_limit - how many top skills to return
    Output: {"job_count", "salary", "top_skills", "jobs"}, see run_form_query().
    """
    params = _Params()
    conditions = _build_conditions(form, params)
    where_sql = " AND ".join(conditions) if conditions else "TRUE"

    if vector is None:
        similarity_sql = "NULL::double precision"
        similarity_filter = ""
    else:
        # <=> is the cosine distance, so 1 - distance is the similarity.
        similarity_sql = f"1 - (t.embedding <=> {params.add(_vector_literal(vector))}::halfvec)"
        similarity_filter = f"WHERE similarity >= {params.add(threshold)}"

    skill_limit_sql = params.add(int(skill_limit))
    job_limit_sql = params.add(int(job_limit))

    query = f"""
        WITH scored AS (
            -- every chunk that passes the filters, with its similarity
            SELECT
                t.job_id,
                t.title,
                t.company_name,
                t.city_name,
                t.seniority_level,
                t.employment_type,
                t.work_type,
                t.skill_names,
                t.min_salary,
                t.max_salary,
                t.salary_currency,
                t.salary_unit_text,
                t.is_salary_disclosed,
                t.posted_date,
                {similarity_sql} AS similarity
            FROM {RAG_TABLE} AS t
            WHERE {where_sql}
        ),

        matched AS (
            -- one row per job: its most similar chunk (above the threshold)
            SELECT DISTINCT ON (job_id) *
            FROM scored
            {similarity_filter}
            ORDER BY job_id, similarity DESC NULLS LAST
        ),

        salary_normalized AS (
            -- same conversion to monthly VND as core/queries.py
            SELECT
                job_id,
                min_salary * currency_rate * unit_rate AS min_monthly_vnd,
                max_salary * currency_rate * unit_rate AS max_monthly_vnd
            FROM (
                SELECT
                    job_id,
                    min_salary,
                    max_salary,
                    CASE UPPER(COALESCE(salary_currency, ''))
                        WHEN 'VND' THEN 1::NUMERIC
                        WHEN 'USD' THEN 26294::NUMERIC
                        WHEN 'EUR' THEN 30500::NUMERIC
                        WHEN 'GBP' THEN 35500::NUMERIC
                        ELSE NULL
                    END AS currency_rate,
                    CASE
                        WHEN LOWER(salary_unit_text) IN ('hour', 'hourly')
                            THEN 160::NUMERIC
                        WHEN LOWER(salary_unit_text) IN ('day', 'daily')
                            THEN 22::NUMERIC
                        WHEN LOWER(salary_unit_text) IN ('week', 'weekly')
                            THEN 4.33::NUMERIC
                        WHEN LOWER(salary_unit_text) IN ('month', 'monthly')
                            THEN 1::NUMERIC
                        WHEN LOWER(salary_unit_text) IN ('year', 'yearly')
                            THEN 1.0 / 12
                        ELSE NULL
                    END AS unit_rate
                FROM matched
                WHERE is_salary_disclosed IS TRUE
            ) AS salary_source
        ),

        salary_data AS (
            SELECT
                min_monthly_vnd,
                max_monthly_vnd,
                (
                    COALESCE(min_monthly_vnd, max_monthly_vnd)
                    + COALESCE(max_monthly_vnd, min_monthly_vnd)
                ) / 2 AS midpoint_monthly_vnd
            FROM salary_normalized
            WHERE min_monthly_vnd IS NOT NULL OR max_monthly_vnd IS NOT NULL
        ),

        salary_summary AS (
            SELECT
                COUNT(*) AS disclosed_job_count,
                ROUND(AVG(min_monthly_vnd)) AS avg_min_monthly_vnd,
                ROUND(AVG(max_monthly_vnd)) AS avg_max_monthly_vnd,
                ROUND((
                    PERCENTILE_CONT(0.5)
                    WITHIN GROUP (ORDER BY midpoint_monthly_vnd)
                )::NUMERIC) AS median_monthly_vnd
            FROM salary_data
        ),

        skill_rows AS (
            -- skills cleaned the same way as core/queries.py
            SELECT
                m.job_id,
                REGEXP_REPLACE(BTRIM(s.skill), '\\s+', ' ', 'g') AS skill_name
            FROM matched AS m
            CROSS JOIN LATERAL UNNEST(m.skill_names) AS s(skill)
            WHERE NULLIF(BTRIM(s.skill), '') IS NOT NULL
        ),

        top_skills AS (
            SELECT
                MIN(skill_name) AS skill_name,
                COUNT(DISTINCT job_id) AS job_count
            FROM skill_rows
            GROUP BY LOWER(skill_name)
            ORDER BY job_count DESC, MIN(skill_name)
            LIMIT {skill_limit_sql}
        )

        SELECT
            (SELECT COUNT(*) FROM matched) AS job_count,
            (SELECT ROW_TO_JSON(s) FROM salary_summary AS s) AS salary,
            (
                SELECT COALESCE(
                    JSON_AGG(k ORDER BY k.job_count DESC, k.skill_name),
                    '[]'::JSON
                )
                FROM top_skills AS k
            ) AS top_skills,
            (
                SELECT COALESCE(
                    JSON_AGG(
                        j
                        ORDER BY
                            j.similarity DESC NULLS LAST,
                            j.posted_date DESC NULLS LAST,
                            j.job_id DESC
                    ),
                    '[]'::JSON
                )
                FROM (
                    SELECT
                        job_id,
                        title,
                        company_name,
                        city_name AS cities,
                        seniority_level,
                        employment_type,
                        work_type,
                        posted_date,
                        ROUND(similarity::NUMERIC, 4) AS similarity
                    FROM matched
                    ORDER BY
                        similarity DESC NULLS LAST,
                        posted_date DESC NULLS LAST,
                        job_id DESC
                    LIMIT {job_limit_sql}
                ) AS j
            ) AS jobs;
    """

    with connection.cursor() as cursor:
        cursor.execute(query, params.values)
        job_count, salary, top_skills, jobs = cursor.fetchone()

    salary = _as_json(salary) or {}
    top_skills = _as_json(top_skills) or []
    jobs = _as_json(jobs) or []

    for job in jobs:
        job["detail_url"] = f"/jobs/{job['job_id']}/"
        if job.get("similarity") is not None:
            job["similarity"] = float(job["similarity"])

    return {
        "job_count": int(job_count),
        # All salary values are monthly VND; None means "no data".
        "salary": {
            key: int(value) if value is not None else None
            for key, value in salary.items()
        },
        "top_skills": [
            {"skill_name": item["skill_name"], "job_count": int(item["job_count"])}
            for item in top_skills
        ],
        "jobs": jobs,
    }


# ---------------------------------------------------------------------------
# Step 3: the function the rest of Jarvis calls
# ---------------------------------------------------------------------------
def describe_filters(form: "QueryMetadata", threshold: float) -> dict:
    """List the filters that were really applied (empty fields are left out).

    The final answer must say which filters were used, so that an empty form
    ("whole market") is never mistaken for a filtered answer.

    Example: {"city_name": ["Hanoi"], "job_titles": ["Data Analyst"],
              "include_expired": False}
    """
    filters: dict[str, Any] = {}

    for name in (
        "city_name",
        "seniority_level",
        "employment_type",
        "work_type",
        "education_level",
        "job_titles",
        "skill_names",
        "semantic_queries",
        "unmatched_skills",
    ):
        value = getattr(form, name)
        if value:
            filters[name] = value

    for name in ("candidate_experience_months", "posted_within_days"):
        value = getattr(form, name)
        if value is not None:
            filters[name] = value

    filters["include_expired"] = form.include_expired

    if form.semantic_queries:
        filters["similarity_threshold"] = threshold

    return filters


def run_form_query(
    form: "QueryMetadata",
    query_vectors: list[list[float]] | None = None,
    job_limit: int = DEFAULT_JOB_LIMIT,
    skill_limit: int = DEFAULT_SKILL_LIMIT,
    threshold: float | None = None,
) -> dict:
    """Run the form and return the numbers for the augmented prompt.

    Input : form          - the QueryMetadata
            query_vectors - one vector per form.semantic_queries, same order
                            (from embed_texts()). Not needed when the form has
                            no semantic queries.
            job_limit     - jobs listed per group
            skill_limit   - top skills listed per group
            threshold     - minimum similarity (default SIMILARITY_THRESHOLD)
    Output: a dict:
        {
          "filters": {...},              # what was applied, see describe_filters()
          "unmatched_skills": ["K8s"],   # skills not in the database
          "groups": [
            {
              "label": "<semantic query>" or None,
              "approximate": True,       # True when a vector was used: the
                                         # counts depend on the threshold
              "job_count": 120,
              "salary": {"disclosed_job_count": 40, "avg_min_monthly_vnd": ...,
                         "avg_max_monthly_vnd": ..., "median_monthly_vnd": ...},
              "top_skills": [{"skill_name": "SQL", "job_count": 90}, ...],
              "jobs": [{"job_id", "title", "company_name", "cities",
                        "seniority_level", "employment_type", "work_type",
                        "posted_date", "similarity", "detail_url"}, ...]
            }
          ]
        }
    Without semantic queries there is exactly one group (label None,
    approximate False). Nothing found is NOT an error: job_count is 0, the
    lists are empty and the salary numbers are None.
    Raises: ValueError if the number of vectors does not match the form.
    """
    if threshold is None:
        threshold = SIMILARITY_THRESHOLD

    queries = form.semantic_queries
    query_vectors = query_vectors or []

    if len(query_vectors) != len(queries):
        raise ValueError(
            f"Expected {len(queries)} query vectors, got {len(query_vectors)}."
        )

    groups = []
    if queries:
        for text, vector in zip(queries, query_vectors):
            group = _run_group(form, vector, threshold, job_limit, skill_limit)
            groups.append({"label": text, "approximate": True, **group})
    else:
        group = _run_group(form, None, threshold, job_limit, skill_limit)
        groups.append({"label": None, "approximate": False, **group})

    return {
        "filters": describe_filters(form, threshold),
        "unmatched_skills": form.unmatched_skills,
        "groups": groups,
    }


# ---------------------------------------------------------------------------
# Tool for choosing the threshold with REAL questions
# ---------------------------------------------------------------------------
def debug_similarity(
    text: str,
    city: str | None = None,
    include_expired: bool = True,
    limit: int = 20,
    deep: int = 300,
    step: int = 25,
) -> None:
    """Print the best jobs for ONE semantic query, with their scores.

    Use it in `python manage.py shell`:

        from jarvis.semantic_queries import debug_similarity
        debug_similarity("Công việc trong lĩnh vực ngân hàng")
        debug_similarity("Xây dựng data pipeline, ETL", city="Hanoi")

    It prints, with the threshold switched OFF:
      (1) the top `limit` jobs, one line each, with rank and score;
      (2) then every `step`-th job down to rank `deep`, to see at which score
          the results stop matching the question;
      (3) how many jobs each candidate threshold would keep.
    """
    from .client import embed_texts
    from .schemas import QueryMetadata

    form = QueryMetadata(
        city_name=[city] if city else [],
        include_expired=include_expired,
        semantic_queries=[text],
    )
    vectors = embed_texts([text])

    top = run_form_query(form, vectors, job_limit=max(limit, deep), threshold=0.0)
    jobs = top["groups"][0]["jobs"]

    print(f"\nQuestion: {text!r}  (city={city}, include_expired={include_expired})")
    print(f"\nTop {limit} jobs:")
    for rank, job in enumerate(jobs[:limit], start=1):
        print(f"  #{rank:<4}{job['similarity']:.4f}  {job['title']}  |  {job['company_name']}")

    print(f"\nThen every {step}th job (to see where the results stop matching):")
    for rank in range(step, len(jobs) + 1, step):
        if rank <= limit:
            continue
        job = jobs[rank - 1]
        print(f"  #{rank:<4}{job['similarity']:.4f}  {job['title']}  |  {job['company_name']}")

    print("\nJobs kept by each threshold:")
    for value in (0.64, 0.66, 0.68, 0.70, 0.72, 0.74, 0.76, 0.78, 0.80):
        count = run_form_query(form, vectors, job_limit=0, threshold=value)["groups"][0]["job_count"]
        print(f"  >= {value:.2f}: {count}")