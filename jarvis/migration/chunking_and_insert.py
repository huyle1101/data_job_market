import os
import sys

import psycopg2
import tiktoken
from dotenv import load_dotenv

load_dotenv()

MAX_TOKENS_PER_CHUNK = 2000
BATCH_SIZE = 500  # Commit in batches to prevent overly large single transactions

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from shared.log_utils import setup_process_log

log = setup_process_log("chunking_insert_embedding")

log.info("Start chunking and insert step")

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
        # Exception, so a bare `except Exception` in the calling Prefect
        # task (or anything else wrapping this) would never catch it, and
        # the whole process/worker would die instead of the task just
        # failing gracefully.
        raise RuntimeError(f"Missing environment variable: {e}") from e
    except psycopg2.OperationalError as e:
        raise RuntimeError(f"Could not connect to database: {e}") from e


PIPELINE_NAME = "job_vector_chunking"


def get_watermark(conn, pipeline_name: str):
    """Returns the last successfully processed inserted_at, or None if never run before."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_inserted_at FROM rag.etl_watermark WHERE pipeline_name = %s",
            (pipeline_name,),
        )
        row = cur.fetchone()
    return row[0] if row else None


def set_watermark(conn, pipeline_name: str, last_inserted_at):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO rag.etl_watermark (pipeline_name, last_inserted_at)
            VALUES (%s, %s)
            ON CONFLICT (pipeline_name) DO UPDATE SET last_inserted_at = EXCLUDED.last_inserted_at
            """,
            (pipeline_name, last_inserted_at),
        )


def chunk_text_by_tokens(text: str, encoding, max_tokens: int = MAX_TOKENS_PER_CHUNK):
    """Splits text into chunks, each containing at most max_tokens tokens."""
    if not text:
        return []

    tokens = encoding.encode(text)
    if len(tokens) <= max_tokens:
        return [text]

    chunks = []
    for start in range(0, len(tokens), max_tokens):
        chunk_tokens = tokens[start : start + max_tokens]
        chunks.append(encoding.decode(chunk_tokens))
    return chunks


def fetch_jobs(conn, since=None, until=None):
    """Fetches jobs along with required metadata.

    If `since` is provided, only jobs with j.inserted_at > since are returned
    (incremental load). `until` bounds the upper end so we never miss rows
    that get inserted mid-run (stable snapshot for this batch).
    """
    query = """
        SELECT
            j.job_id,
            jd.job_description,
            j.title,
            j.job_url,
            c.company_name,
            (
                SELECT array_to_string(array_agg(DISTINCT ci.city_name ORDER BY ci.city_name), ', ')
                FROM main.bridge_job_city bjc
                JOIN main.city ci ON ci.city_id = bjc.city_id
                WHERE bjc.job_id = j.job_id
            ) AS city_name,
            i.industry_name,
            j.seniority_level,
            j.education_level,
            j.employment_type,
            j.work_type,
            (
                SELECT array_agg(DISTINCT s.skill_name)
                FROM main.bridge_job_skill bjs
                JOIN main.skills s ON s.skill_id = bjs.skill_id
                WHERE bjs.job_id = j.job_id
            ) AS skill_names,
            j.min_salary,
            j.max_salary,
            j.salary_currency,
            j.salary_unit_text,
            j.is_salary_disclosed,
            j.min_months_of_experience,
            j.max_months_of_experience,
            to_date(j.posted_date_key::text, 'YYYYMMDD') AS posted_date,
            to_date(j.due_date_key::text, 'YYYYMMDD') AS due_date
        FROM main.job j
        JOIN main.job_details jd ON jd.job_id = j.job_id
        LEFT JOIN main.company c ON c.company_id = j.company_id
        LEFT JOIN main.industry i ON i.industry_id = j.industry_id
        WHERE (%(since)s IS NULL OR j.inserted_at > %(since)s)
          AND (%(until)s IS NULL OR j.inserted_at <= %(until)s);
    """
    with conn.cursor() as cur:
        cur.execute(query, {"since": since, "until": until})
        rows = cur.fetchall()
        columns = [desc[0] for desc in cur.description]
    return [dict(zip(columns, row)) for row in rows]


INSERT_SQL = """
    INSERT INTO rag.vector_table (
        job_id, chunk_index, job_description_chunk,
        title, job_url, company_name, city_name, industry_name,
        seniority_level, education_level, employment_type, work_type,
        skill_names, min_salary, max_salary, salary_currency, salary_unit_text,
        is_salary_disclosed, min_months_of_experience, max_months_of_experience,
        posted_date, due_date
    ) VALUES (
        %(job_id)s, %(chunk_index)s, %(chunk_content)s,
        %(title)s, %(job_url)s, %(company_name)s, %(city_name)s, %(industry_name)s,
        %(seniority_level)s, %(education_level)s, %(employment_type)s, %(work_type)s,
        %(skill_names)s, %(min_salary)s, %(max_salary)s, %(salary_currency)s, %(salary_unit_text)s,
        %(is_salary_disclosed)s, %(min_months_of_experience)s, %(max_months_of_experience)s,
        %(posted_date)s, %(due_date)s
    )
    ON CONFLICT (job_id, chunk_index) DO UPDATE SET
        job_description_chunk = EXCLUDED.job_description_chunk,
        title = EXCLUDED.title,
        job_url = EXCLUDED.job_url,
        company_name = EXCLUDED.company_name,
        city_name = EXCLUDED.city_name,
        industry_name = EXCLUDED.industry_name,
        seniority_level = EXCLUDED.seniority_level,
        education_level = EXCLUDED.education_level,
        employment_type = EXCLUDED.employment_type,
        work_type = EXCLUDED.work_type,
        skill_names = EXCLUDED.skill_names,
        min_salary = EXCLUDED.min_salary,
        max_salary = EXCLUDED.max_salary,
        salary_currency = EXCLUDED.salary_currency,
        salary_unit_text = EXCLUDED.salary_unit_text,
        is_salary_disclosed = EXCLUDED.is_salary_disclosed,
        min_months_of_experience = EXCLUDED.min_months_of_experience,
        max_months_of_experience = EXCLUDED.max_months_of_experience,
        posted_date = EXCLUDED.posted_date,
        due_date = EXCLUDED.due_date;
"""


def main(incremental: bool = True):
    encoding = tiktoken.get_encoding("cl100k_base")
    conn = get_connection()

    try:
        # Snapshot the DB's current time up front so the batch has a stable
        # upper bound — rows inserted by the source pipeline *while this
        # script is running* will simply be picked up on the *next* run,
        # instead of being silently missed or double-counted.
        with conn.cursor() as cur:
            cur.execute("SELECT now()")
            run_start_time = cur.fetchone()[0]

        since = get_watermark(conn, PIPELINE_NAME) if incremental else None
        if incremental:
            log.info(f"Incremental run. Watermark (last run): {since}")
        else:
            log.info("Full run (no watermark filter).")

        jobs = fetch_jobs(conn, since=since, until=run_start_time)
        total_jobs = len(jobs)
        total_chunks = 0
        jobs_with_multiple_chunks = 0

        with conn.cursor() as cur:
            for i, job in enumerate(jobs, start=1):
                chunks = chunk_text_by_tokens(job["job_description"], encoding)
                if len(chunks) > 1:
                    jobs_with_multiple_chunks += 1

                for idx, chunk_content in enumerate(chunks):
                    params = dict(job)
                    params["chunk_index"] = idx
                    params["chunk_content"] = chunk_content
                    cur.execute(INSERT_SQL, params)
                    total_chunks += 1

                # Clean up only the *orphaned* leftover chunk_index rows (e.g.
                # if the description got shorter and now produces fewer
                # chunks than before). Rows that match an existing
                # (job_id, chunk_index) are handled by ON CONFLICT DO UPDATE
                # above, which deliberately does NOT touch the `embedding`
                # column -- so previously computed embeddings are preserved
                # instead of being wiped back to NULL on every re-run.
                cur.execute(
                    "DELETE FROM rag.vector_table WHERE job_id = %s AND chunk_index >= %s",
                    (job["job_id"], len(chunks)),
                )

                # Batch commit to prevent keeping a giant transaction open
                if i % BATCH_SIZE == 0:
                    conn.commit()
                    log.info(f"Processed {i}/{total_jobs} jobs...")

        # Only advance the watermark after all rows have committed successfully,
        # so a crash mid-run doesn't cause the next run to skip these jobs.
        set_watermark(conn, PIPELINE_NAME, run_start_time)
        conn.commit()  # Commit remaining records + watermark

        log.info(f"\nIncremental insert completed.")
        log.info(f"Total jobs processed: {total_jobs}")
        log.info(f"Total chunks inserted: {total_chunks}")
        log.info(f"Jobs split into multiple chunks: {jobs_with_multiple_chunks}")

        return {
            "total_jobs": total_jobs,
            "total_chunks": total_chunks,
            "jobs_with_multiple_chunks": jobs_with_multiple_chunks,
        }

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()