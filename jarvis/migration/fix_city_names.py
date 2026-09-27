"""
One-off backfill script to fix the city_name fan-out bug in rag.vector_table.

Background: the original chunking/insert script joined main.bridge_job_city
directly (a many-to-many bridge table) instead of aggregating it. For any
job posted in 2+ cities, this caused the per-job DELETE-then-INSERT loop to
process the same job_id multiple times (once per city), with each iteration
wiping out the previous one -- leaving only the LAST city's chunks behind,
and silently dropping the others.

This script re-derives the correct, complete city_name (all cities joined
into one comma-separated string, alphabetically ordered -- matching the
ORDER BY used in chunking_and_insert.py) straight from the source
(main.bridge_job_city / main.city) and updates ONLY the city_name column
for affected rows. It never touches job_description_chunk, embedding, or
any other column.

Usage:
    python fix_city_names.py          # dry-run (default): shows what WOULD
                                       # change, makes no writes
    python fix_city_names.py --apply  # actually performs the UPDATE
"""

import argparse
import os
import sys

import psycopg2
from dotenv import load_dotenv

load_dotenv()

# Shared CTEs used by both the dry-run SELECT and the real UPDATE, so the
# two can never drift out of sync with each other.
#
# multi_city_jobs: only jobs with 2+ rows in the bridge table could possibly
# have been hit by the original bug, so we scope everything to just those --
# smaller blast radius, faster, and leaves already-correct rows untouched.
#
# correct_city: the single source of truth for what city_name SHOULD be,
# computed fresh from main.bridge_job_city / main.city.
COMMON_CTES = """
    WITH multi_city_jobs AS (
        SELECT bjc.job_id
        FROM main.bridge_job_city bjc
        GROUP BY bjc.job_id
        HAVING COUNT(*) >= 2
    ),
    correct_city AS (
        SELECT
            bjc.job_id,
            array_to_string(
                array_agg(DISTINCT ci.city_name ORDER BY ci.city_name), ', '
            ) AS correct_city_name
        FROM main.bridge_job_city bjc
        JOIN main.city ci ON ci.city_id = bjc.city_id
        WHERE bjc.job_id IN (SELECT job_id FROM multi_city_jobs)
        GROUP BY bjc.job_id
    )
"""

FIND_AFFECTED_ROWS_SQL = (
    COMMON_CTES
    + """
    SELECT
        v.id,
        v.job_id,
        v.chunk_index,
        v.city_name AS current_city_name,
        correct_city.correct_city_name
    FROM rag.vector_table v
    JOIN correct_city ON correct_city.job_id = v.job_id
    WHERE v.city_name IS DISTINCT FROM correct_city.correct_city_name
    ORDER BY v.job_id, v.chunk_index;
"""
)

APPLY_FIX_SQL = (
    COMMON_CTES
    + """
    UPDATE rag.vector_table v
    SET city_name = correct_city.correct_city_name
    FROM correct_city
    WHERE correct_city.job_id = v.job_id
      AND v.city_name IS DISTINCT FROM correct_city.correct_city_name;
"""
)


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


def find_affected_rows(conn):
    with conn.cursor() as cur:
        cur.execute(FIND_AFFECTED_ROWS_SQL)
        return cur.fetchall()


def apply_fix(conn) -> int:
    """Runs the actual UPDATE, touching only the city_name column. Returns
    the number of rows updated."""
    with conn.cursor() as cur:
        cur.execute(APPLY_FIX_SQL)
        return cur.rowcount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually perform the UPDATE. Without this flag, runs a dry-run only.",
    )
    args = parser.parse_args()

    conn = get_connection()
    try:
        if not args.apply:
            rows = find_affected_rows(conn)
            if not rows:
                print("Dry-run: no rows need fixing. Nothing to do.")
                return

            print(f"Dry-run: {len(rows)} row(s) would be updated:\n")
            print(f"{'job_id':<40} {'chunk':<6} {'current city_name':<30} -> corrected")
            print("-" * 110)
            for _id, job_id, chunk_index, current_city_name, correct_city_name in rows:
                print(
                    f"{job_id:<40} {chunk_index:<6} "
                    f"{str(current_city_name):<30} -> {correct_city_name}"
                )
            print(
                f"\n{len(rows)} row(s) would be updated. "
                "Re-run with --apply to actually make this change."
            )
        else:
            updated = apply_fix(conn)
            conn.commit()
            print(f"Applied fix. {updated} row(s) updated in rag.vector_table.")
            print("job_description_chunk, embedding and all other columns were left untouched.")

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()