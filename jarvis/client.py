from __future__ import annotations

from itertools import cycle
from threading import Lock

from django.conf import settings
from google import genai
from google.genai import errors, types


RETRYABLE_CODES = {401, 403, 429, 500, 502, 503, 504}

_key_cycle = cycle(settings.GEMINI_API_KEYS)
_key_lock = Lock()


from . import rag_log  # noqa: E402


def _next_key() -> str:
    with _key_lock:
        return next(_key_cycle)


def generate_text(
    prompt: str,
    system_instruction: str = "",
    max_key_attempts: int = 5,
    response_schema: dict | None = None,
    temperature: float = 0.2,
    max_output_tokens: int = 500,
) -> str:
    """Call Gemini and return its answer as text.

    Input : prompt             - the user's text
            system_instruction - the instructions for Gemini
            response_schema    - optional JSON schema (see build_response_schema()).
                                 When given, Gemini must answer with JSON that
                                 follows the schema.
            temperature        - 0 = always the same answer, higher = more varied
            max_output_tokens  - the answer is cut after this many tokens
    Output: Gemini's answer. With response_schema it is a JSON text, e.g.
            '{"work_type": ["Remote"], "job_titles": [], ...}'
            which parse_query_metadata() can read.

    Called with only `prompt` (and maybe `system_instruction`), it behaves
    exactly as before.
    """
    prompt = prompt.strip()

    if not prompt:
        raise ValueError("Prompt cannot be empty.")

    if not settings.GEMINI_API_KEYS:
        raise RuntimeError("No Gemini API keys are configured.")

    models = tuple(
        dict.fromkeys(
            [
                settings.GEMINI_MODEL,
                settings.GEMINI_FALLBACK_MODEL,
            ]
        )
    )

    attempts = min(max_key_attempts, len(settings.GEMINI_API_KEYS))
    last_error: Exception | None = None

    _t0 = rag_log.clock()
    _tries = 0

    for model in models:
        for _ in range(attempts):
            _tries += 1
            try:
                config = types.GenerateContentConfig(
                    system_instruction=system_instruction or None,
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                    response_mime_type="application/json" if response_schema else None,
                    response_schema=response_schema,
                )

                with genai.Client(api_key=_next_key()) as client:
                    response = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=config,
                    )

                text = (response.text or "").strip()
                if text:
                    rag_log.note_llm(model, model != models[0], _tries, rag_log.clock() - _t0)

                if not text:
                    raise RuntimeError("Gemini returned an empty response.")

                return text

            except errors.APIError as exc:
                last_error = exc
                code = getattr(exc, "code", None)

                if code == 404:
                    break

                if code not in RETRYABLE_CODES:
                    raise

    raise RuntimeError("Gemini is temporarily unavailable.") from last_error

EMBEDDING_DIMENSIONS = 3072  # must match the halfvec(3072) column in rag.vector_table


def embed_texts(
    texts: list[str],
    task_type: str = "RETRIEVAL_QUERY",
    output_dimensionality: int = EMBEDDING_DIMENSIONS,
    max_key_attempts: int = 5,
) -> list[list[float]]:
    """Turn texts into embedding vectors, in ONE call to Gemini.

    Input : texts                 - the texts to embed, e.g. the form's
                                    semantic_queries
            task_type             - RETRIEVAL_QUERY for a user's question
            output_dimensionality - must equal the vector size stored in the
                                    database (3072)
    Output: one vector (list of floats) per text, in the same order.

    Example:
        embed_texts(["Công việc trong lĩnh vực ngân hàng"])
            -> [[0.012, -0.034, ...]]      # 1 vector with 3072 numbers
    """
    texts = [text.strip() for text in texts]

    if not texts or any(not text for text in texts):
        raise ValueError("Texts to embed cannot be empty.")

    if not settings.GEMINI_API_KEYS:
        raise RuntimeError("No Gemini API keys are configured.")

    model = getattr(settings, "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
    attempts = min(max_key_attempts, len(settings.GEMINI_API_KEYS))
    last_error: Exception | None = None

    for _ in range(attempts):
        try:
            config = types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=output_dimensionality,
            )

            with genai.Client(api_key=_next_key()) as client:
                response = client.models.embed_content(
                    model=model,
                    contents=texts,
                    config=config,
                )

            vectors = [list(item.values) for item in response.embeddings]

            if len(vectors) != len(texts):
                raise RuntimeError("Gemini returned a wrong number of embeddings.")

            return vectors

        except errors.APIError as exc:
            last_error = exc
            code = getattr(exc, "code", None)

            if code not in RETRYABLE_CODES:
                raise

    raise RuntimeError("Gemini embedding is temporarily unavailable.") from last_error