"""
jarvis/schema_context.py

"""
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'django_core.settings')
from dotenv import load_dotenv
from django.db import connection

load_dotenv()

# Full table name, read from .env. Example line in .env:
#   RAG_TABLE=rag.vector_table
table = os.getenv("RAG_TABLE")

# Columns whose values become a fixed list for Gemini.
ENUM_COLUMNS = [
    "city_name",
    "seniority_level",
    "employment_type",
    "work_type",
    "education_level",
]

# Columns stored as text[] (one job can have several values, e.g. two cities).
# They need UNNEST to be split into one value per row.
ARRAY_COLUMNS = {"city_name"}


def load_enum_values() -> list:
    """Return the distinct values of every enum column.

    e.g. work type -> a list of enum values of work type
    """


    result = []
    with connection.cursor() as cursor:
        for column in ENUM_COLUMNS:

            if column in ARRAY_COLUMNS:
                sql = (
                    f"SELECT DISTINCT v FROM {table}, UNNEST({column}) AS v "
                    f"WHERE v IS NOT NULL"
                )
            else:
                sql = (
                    f"SELECT DISTINCT {column} FROM {table} "
                    f"WHERE {column} IS NOT NULL"
                )
            cursor.execute(sql)
            rows = cursor.fetchall()  # e.g. [("Remote",), ("Hybrid",)]

            values = sorted(r[0] for r in rows)
            result.append((column, values))
    return result
print(load_enum_values())