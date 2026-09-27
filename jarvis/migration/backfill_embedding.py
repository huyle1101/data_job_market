import os
import sys
import time
from collections import deque

import psycopg2
import tiktoken
from dotenv import load_dotenv
from google import genai
from google.genai import types
from google.genai import errors as genai_errors

load_dotenv()

EMBEDDING_MODEL = "gemini-embedding-001"

# Must match the dimension the `embedding` column was created with
# (e.g. `embedding vector(3072)`). 3072 is gemini-embedding-001's native,
# full-precision output size (the model also supports truncating down to
# 768 or 1536 via output_dimensionality, as a storage/speed trade-off --
# but 3072 is the default/most accurate). Override via env var if your
# column uses a different (e.g. truncated) dimension.
EMBEDDING_DIMENSION = 3072

# RETRIEVAL_DOCUMENT is the correct task_type for text that will be *indexed*
# and later searched against (as opposed to RETRIEVAL_QUERY, used for the
# user's search query at query time).
TASK_TYPE = "RETRIEVAL_DOCUMENT"


RPM_LIMIT = 100
TPM_LIMIT = 30000

# Smaller batches mean each single call has a smaller token footprint, so the
# rate limiter below can pace things smoothly instead of one huge batch
# blowing through the whole TPM budget in one shot.
BATCH_SIZE = 10

MAX_RETRIES = 6
INITIAL_BACKOFF_SECONDS = 15

# Only used to *estimate* token counts for pacing requests against Gemini's
# TPM limit. This is OpenAI's tokenizer, not Gemini's -- the count won't be
# exact, but it's a close enough proxy to avoid hammering the rate limit.
_encoding = tiktoken.get_encoding("cl100k_base")


class RateLimiter:
    """Proactively paces requests to stay under a requests-per-minute AND
    tokens-per-minute budget, using a sliding 60s window. This runs *before*
    each call, so it prevents 429s instead of just reacting to them."""

    def __init__(self, rpm_limit: int, tpm_limit: int):
        self.rpm_limit = rpm_limit
        self.tpm_limit = tpm_limit
        self._events = deque()  # (timestamp, token_count)

    def _prune(self, now: float):
        while self._events and now - self._events[0][0] > 180:
            self._events.popleft()

    def wait_for_slot(self, estimated_tokens: int):
        while True:
            now = time.monotonic()
            self._prune(now)

            request_count = len(self._events)
            token_count = sum(t for _, t in self._events)

            if (
                request_count < self.rpm_limit
                and token_count + estimated_tokens <= self.tpm_limit
            ):
                return

            # Sleep until the oldest event ages out of the 60s window
            oldest_ts, _ = self._events[0]
            sleep_for = max(0.5, 180 - (now - oldest_ts))
            time.sleep(sleep_for)

    def record(self, tokens_used: int):
        self._events.append((time.monotonic(), tokens_used))


def estimate_tokens(texts) -> int:
    return sum(len(_encoding.encode(t)) for t in texts)


def get_connection():
    try:
        return psycopg2.connect(
            host=os.environ["DB_HOST"],
            port=os.environ.get("PG_PORT", "5432"),
            dbname=os.environ["DB_NAME"],
            user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
        )
    except KeyError as e:
        sys.exit(f"Missing environment variable: {e}")
    except psycopg2.OperationalError as e:
        sys.exit(f"Could not connect to database: {e}")


def get_genai_client():
    api_key = os.environ.get("GEMINI_KEY_5")
    if not api_key:
        sys.exit("Missing environment variable: GEMINI_KEY_5")
    return genai.Client(api_key=api_key)


def fetch_rows_missing_embedding(conn, limit: int):
    """Pulls the next batch of rows that don't have an embedding yet."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, job_description_chunk
            FROM rag.vector_table
            WHERE embedding IS NULL
            ORDER BY id
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def embed_batch_with_retry(client, texts, limiter: RateLimiter):
    """Calls Gemini embed_content for a batch of texts. Waits for a rate-limit
    slot before every attempt, and still retries with backoff as a safety net
    in case of a burst from other processes sharing the same API key, or a
    transient server-side error."""
    estimated_tokens = estimate_tokens(texts)
    backoff = INITIAL_BACKOFF_SECONDS

    for attempt in range(1, MAX_RETRIES + 1):
        limiter.wait_for_slot(estimated_tokens)
        try:
            result = client.models.embed_content(
                model=EMBEDDING_MODEL,
                contents=texts,
                config=types.EmbedContentConfig(
                    task_type=TASK_TYPE,
                    output_dimensionality=EMBEDDING_DIMENSION,
                ),
            )
            limiter.record(estimated_tokens)

            # Defensive check: gemini-embedding-001 is documented to return
            # embeddings in the same order, one per input -- but never trust
            # a third-party API blindly when the result feeds straight back
            # into a UPDATE ... WHERE id = ... by position.
            if len(result.embeddings) != len(texts):
                raise RuntimeError(
                    f"Embedding count mismatch: sent {len(texts)} texts, "
                    f"got {len(result.embeddings)} embeddings back"
                )
            return [e.values for e in result.embeddings]

        except genai_errors.ClientError as e:
            # Still record the attempt even on failure -- it counted against
            # the quota on Google's side, so our local tracker should reflect
            # that too, or we'd keep under-estimating usage.
            limiter.record(estimated_tokens)

            if attempt == MAX_RETRIES:
                raise
            print(
                f"  Embedding call failed ({e}); retrying in {backoff}s "
                f"(attempt {attempt}/{MAX_RETRIES})..."
            )
            time.sleep(backoff)
            backoff *= 2

    raise RuntimeError("Unreachable")  # safeguard, should never hit this


def to_pgvector_literal(values) -> str:
    """Formats a list of floats as a pgvector text literal, e.g. '[0.1,0.2,...]'."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def main():
    client = get_genai_client()
    conn = get_connection()
    limiter = RateLimiter(RPM_LIMIT, TPM_LIMIT)

    total_updated = 0
    try:
        while True:
            rows = fetch_rows_missing_embedding(conn, BATCH_SIZE)
            if not rows:
                break

            ids = [row_id for row_id, _ in rows]
            # Guard against NULL/empty chunk text, which the API would reject
            texts = [chunk_text or "" for _, chunk_text in rows]

            embeddings = embed_batch_with_retry(client, texts, limiter)

            with conn.cursor() as cur:
                for row_id, embedding in zip(ids, embeddings):
                    cur.execute(
                        "UPDATE rag.vector_table SET embedding = %s::vector WHERE id = %s",
                        (to_pgvector_literal(embedding), row_id),
                    )
            conn.commit()

            total_updated += len(rows)
            print(f"Embedded {total_updated} rows so far...")

        print(f"\nBackfill completed. Total rows embedded: {total_updated}")

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()