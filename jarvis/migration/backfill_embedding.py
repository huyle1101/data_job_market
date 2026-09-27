import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import time
from collections import deque

import psycopg2
import tiktoken
from dotenv import load_dotenv
from google import genai
from google.genai import types
from google.genai import errors as genai_errors
from shared.log_utils import setup_process_log

log = setup_process_log("chunking_insert_embedding")

log.info("Start embedding step")


load_dotenv()

EMBEDDING_MODEL = "gemini-embedding-001"

# Must match the dimension the `embedding` column was created with
# (e.g. `embedding vector(3072)`). 3072 is gemini-embedding-001's native,
# full-precision output size (the model also supports truncating down to
# 768 or 1536 via output_dimensionality, as a storage/speed trade-off --
# but 3072 is the default/most accurate). Override via env var if your
# column uses a different (e.g. truncated) dimension.
EMBEDDING_DIMENSION = int(os.environ.get("EMBEDDING_DIMENSION", "3072"))

# RETRIEVAL_DOCUMENT is the correct task_type for text that will be *indexed*
# and later searched against (as opposed to RETRIEVAL_QUERY, used for the
# user's search query at query time).
TASK_TYPE = "RETRIEVAL_DOCUMENT"

# Free tier limits as of writing: 100 RPM / 30,000 TPM / 1,000 RPD.
# Override these via env vars once you're on a paid tier with higher limits.
RPM_LIMIT = int(os.environ.get("GEMINI_RPM_LIMIT", "100"))
TPM_LIMIT = int(os.environ.get("GEMINI_TPM_LIMIT", "30000"))

# Smaller batches mean each single call has a smaller token footprint, so the
# rate limiter below can pace things smoothly instead of one huge batch
# blowing through the whole TPM budget in one shot.
BATCH_SIZE = 10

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
        while self._events and now - self._events[0][0] > 60:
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
            sleep_for = max(0.5, 60 - (now - oldest_ts))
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
        # Raise instead of sys.exit(): SystemExit is not a subclass of
        # Exception, so a bare `except Exception` in a caller (e.g. a
        # Prefect task) would never catch it, and the whole process would
        # die instead of the task just failing gracefully.
        raise RuntimeError(f"Missing environment variable: {e}") from e
    except psycopg2.OperationalError as e:
        raise RuntimeError(f"Could not connect to database: {e}") from e


# Each of these must be an API key from a DIFFERENT Google Cloud project
# (Gemini's RPM/TPM/RPD quotas are enforced per-project, not per-key -- keys
# from the same project would just share one quota and rotating between them
# would do nothing for throughput).
API_KEY_ENV_VARS = ["GEMINI_KEY_15", "GEMINI_KEY_17", "GEMINI_KEY_25"]

# How many times to retry on a given key before giving up on it and moving
# to the next one in the pool. Kept low because we have 2 other keys as
# fallback -- no need to burn a long backoff on a key that keeps failing.
MAX_RETRIES_PER_KEY = 3


class GeminiKeyPool:
    """Holds one genai.Client + one independent RateLimiter per API key.
    Batches are distributed round-robin across keys (spreading load evenly
    across each project's separate quota), and if a key keeps failing, the
    same batch fails over to the next key in the pool before giving up."""

    def __init__(self, env_var_names):
        self.entries = []
        for name in env_var_names:
            api_key = os.environ.get(name)
            if not api_key:
                log.info(f"  Warning: {name} is not set in the environment -- skipping this key.")
                continue
            self.entries.append(
                {
                    "name": name,
                    "client": genai.Client(api_key=api_key),
                    "limiter": RateLimiter(RPM_LIMIT, TPM_LIMIT),
                }
            )

        if not self.entries:
            raise RuntimeError(
                "No valid Gemini API keys found. Set at least one of: "
                + ", ".join(env_var_names)
            )

        self._next_start_index = 0

    def __len__(self):
        return len(self.entries)

    def next_rotation_order(self):
        """Returns all entries starting from the next round-robin position,
        wrapping around -- e.g. call 1: [key15, key17, key25],
        call 2: [key17, key25, key15], call 3: [key25, key15, key17], ...
        The caller tries them in this order (first = this batch's primary
        key, the rest = failover if the primary keeps failing)."""
        start = self._next_start_index
        self._next_start_index = (self._next_start_index + 1) % len(self.entries)
        return [self.entries[(start + i) % len(self.entries)] for i in range(len(self.entries))]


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


def embed_batch_with_retry(pool: GeminiKeyPool, texts):
    """Calls Gemini embed_content for a batch of texts. Tries keys in
    round-robin order (so load is spread evenly across each project's
    independent quota), and fails over to the next key in the pool if the
    current one keeps erroring out after a few retries with backoff."""
    estimated_tokens = estimate_tokens(texts)
    last_error = None

    for entry in pool.next_rotation_order():
        name, client, limiter = entry["name"], entry["client"], entry["limiter"]
        backoff = INITIAL_BACKOFF_SECONDS

        for attempt in range(1, MAX_RETRIES_PER_KEY + 1):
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

                # Defensive check: gemini-embedding-001 is documented to
                # return embeddings in the same order, one per input -- but
                # never trust a third-party API blindly when the result
                # feeds straight back into an UPDATE ... WHERE id = ...
                # by position.
                if len(result.embeddings) != len(texts):
                    raise RuntimeError(
                        f"Embedding count mismatch: sent {len(texts)} texts, "
                        f"got {len(result.embeddings)} embeddings back"
                    )
                return [e.values for e in result.embeddings]

            except genai_errors.ClientError as e:
                # Still record the attempt even on failure -- it counted
                # against this key's quota on Google's side, so our local
                # tracker should reflect that too.
                limiter.record(estimated_tokens)
                last_error = e

                if attempt == MAX_RETRIES_PER_KEY:
                    log.info(f"  [{name}] exhausted after {attempt} attempts ({e}); trying next key...")
                    break
                log.info(
                    f"  [{name}] call failed ({e}); retrying in {backoff}s "
                    f"(attempt {attempt}/{MAX_RETRIES_PER_KEY})..."
                )
                time.sleep(backoff)
                backoff *= 2

    raise RuntimeError(f"All {len(pool)} Gemini keys exhausted. Last error: {last_error}")


def to_pgvector_literal(values) -> str:
    """Formats a list of floats as a pgvector text literal, e.g. '[0.1,0.2,...]'."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def main():
    pool = GeminiKeyPool(API_KEY_ENV_VARS)
    log.info(f"Loaded {len(pool)} Gemini API key(s): "
          + ", ".join(e["name"] for e in pool.entries))
    conn = get_connection()

    total_updated = 0
    try:
        while True:
            rows = fetch_rows_missing_embedding(conn, BATCH_SIZE)
            if not rows:
                break

            ids = [row_id for row_id, _ in rows]
            # Guard against NULL/empty chunk text, which the API would reject
            texts = [chunk_text or "" for _, chunk_text in rows]

            embeddings = embed_batch_with_retry(pool, texts)

            with conn.cursor() as cur:
                for row_id, embedding in zip(ids, embeddings):
                    cur.execute(
                        "UPDATE rag.vector_table SET embedding = %s::vector WHERE id = %s",
                        (to_pgvector_literal(embedding), row_id),
                    )
            conn.commit()

            total_updated += len(rows)
            log.info(f"Embedded {total_updated} rows so far...")

        log.info(f"\nBackfill completed. Total rows embedded: {total_updated}")

        return {"total_embedded": total_updated}

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()