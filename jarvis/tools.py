import logging

from jarvis.client import embed_texts, generate_text
from jarvis.prompts import build_retrieval_input, build_retrieval_prompt
from jarvis.schema_context import load_enum_values, load_skill_lookup
from jarvis.schemas import (
    QueryMetadata,
    ToolResult,
    build_response_schema,
    parse_query_metadata,
)
from jarvis.semantic_queries import run_form_query


logger = logging.getLogger(__name__)

# Output limit for the Gemini call that fills in the form. The JSON of the form
# is small (a few hundred tokens); the rest is room for "thinking" tokens, which
# count toward this limit on some Gemini models. If the form comes back empty
# or broken (ValueError while parsing), raise this number first.
FORM_MAX_OUTPUT_TOKENS = 1500


class RetrievalError(Exception):
    """A real failure while answering a question (not "no data found").

    stage = "form"   -> Gemini or the database failed while filling in the form
    stage = "search" -> the embedding call or the SQL query failed

    The router catches this and shows a friendly "please try again later"
    message. The technical reason is only written to the log.
    """

    def __init__(self, stage: str):
        super().__init__("Retrieval failed at stage: " + stage)
        self.stage = stage


def fill_form(question: str, history: list[str] | None = None) -> QueryMetadata:
    """Step 1: let Gemini fill in the form (QueryMetadata) for one question.

    history: the user's earlier questions in this conversation, oldest first (or None).
    Only used to understand follow-ups such as "what about Hanoi?".

    Input : question - the user's question, e.g.
                       "Luong Data Analyst o Ha Noi co nhieu khong?"
    Output: a QueryMetadata, e.g. job_titles=["Data Analyst"],
            city_name=["Ha Noi"], include_expired=True
    Raises: RetrievalError("form") on any failure (Gemini, database, bad JSON).
    """
    try:
        enums = load_enum_values()
        skill_lookup = load_skill_lookup()

        raw = generate_text(
            prompt=build_retrieval_input(question, history),
            system_instruction=build_retrieval_prompt(enums),
            response_schema=build_response_schema(enums),
            max_output_tokens=FORM_MAX_OUTPUT_TOKENS,
        )
        return parse_query_metadata(raw, enums, skill_lookup)
    except Exception as exc:
        logger.exception("fill_form failed")
        raise RetrievalError("form") from exc


def _collect_sources(data: dict) -> list:
    """Collect the jobs of every group for the job cards, without duplicates.

    Input : data - the result of run_form_query()
    Output: a list of dicts with the same keys the job cards already use:
            job_id, title, company_name, cities, url
            (run_form_query calls the last one "detail_url").
    """
    sources = []
    seen = set()
    for group in data["groups"]:
        for job in group["jobs"]:
            if job["job_id"] in seen:
                continue
            seen.add(job["job_id"])
            sources.append(
                {
                    "job_id": job["job_id"],
                    "title": job["title"],
                    "company_name": job["company_name"],
                    "cities": job["cities"],
                    "url": job["detail_url"],
                }
            )
    return sources


def retrieve(form: QueryMetadata) -> ToolResult:
    """Step 2: run the form on the database.

    Input : form - the QueryMetadata from fill_form()
    Output: ToolResult(name="retrieve",
                       filters=the filters that were applied,
                       data=the dict from run_form_query() (groups, numbers),
                       sources=jobs for the job cards)
    Raises: RetrievalError("search") on any failure. If the embedding fails,
            the whole question fails (we never run the SQL without the vector
            part, because that would return many more jobs without telling
            the user).
    """
    try:
        query_vectors = None
        if form.semantic_queries:
            query_vectors = embed_texts(form.semantic_queries)

        data = run_form_query(form, query_vectors=query_vectors)
        return ToolResult(
            "retrieve",
            data["filters"],
            data,
            _collect_sources(data),
        )
    except Exception as exc:
        logger.exception("retrieve failed")
        raise RetrievalError("search") from exc


def retrieve_for_question(question: str) -> ToolResult:
    """Step 1 + step 2 for one question. Raises RetrievalError."""
    return retrieve(fill_form(question))