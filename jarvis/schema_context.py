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

"""
jarvis/schema_context.py

Reads the allowed values of every "enum" column (a column with a small set of
values, such as work_type) from the database, so they can later be pasted
into the prompt that tells Gemini how to fill in the form.

It also handles skills. There are ~2,600 skill names, too many for the prompt,
so a skill written by Gemini is checked AFTERWARDS against a lookup dict built
from the database (see the "Skills" section at the bottom of this file).
"""
import os
import re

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

    Input : nothing (uses `table`, ENUM_COLUMNS and ARRAY_COLUMNS above).
    Output: a list of (column, values) pairs, in the order of ENUM_COLUMNS.
            Example (illustrative):
                [
                    ("city_name",       ["Da Nang", "Ha Noi", "Ho Chi Minh"]),
                    ("seniority_level", ["Junior", "Senior"]),
                    ("employment_type", ["Full-time", "Part-time"]),
                    ("work_type",       ["Hybrid", "On-site", "Remote"]),
                    ("education_level", []),   # a column with no values gives []
                ]

    How the result can be used later (one bullet per column in the prompt):
        for column, values in load_enum_values():
            print(f"- {column}: " + " | ".join(values))
        -> "- work_type: Hybrid | On-site | Remote"
    """
    if not table:
        raise RuntimeError(
            "RAG_TABLE is not set. Add it to .env, e.g. RAG_TABLE=rag.vector_table"
        )

    result = []
    with connection.cursor() as cursor:
        for column in ENUM_COLUMNS:
            # Table and column names cannot be passed as %s parameters. Here they
            # come from .env and from the hard-coded list above (never from user
            # input), so putting them into the SQL text is safe.
            if column in ARRAY_COLUMNS:
                # One job with {"Ha Noi", "Bac Ninh"} becomes two rows:
                # "Ha Noi" and "Bac Ninh"; DISTINCT then removes repeats.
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

            # Each row is a one-element tuple, so r[0] is the value.
            # DISTINCT in the SQL already removed duplicates; we only sort.
            #   [("Remote",), ("Hybrid",)] -> ["Hybrid", "Remote"]
            values = sorted(r[0] for r in rows)
            result.append((column, values))
    return result


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------
# How the four functions below work together (used when Gemini's answer is
# turned into the form):
#
#     lookup = load_skill_lookup()               # once per question
#     for skill in gemini_skills:                # e.g. ["power bi", "mysql", "K8s"]
#         add_skill_to_form(skill, lookup, form)
#     move_unmatched_to_semantic(form)           # once, after the loop
#
# Result in the form:
#     form.skill_names      = [["Power BI"], ["My SQL", "MySQL"]]   skills found in the DB
#     form.unmatched_skills = ["K8s"]                               skills NOT in the DB
#     form.semantic_queries = [... "(K8s)" added to every query]    so "K8s" is not lost


def normalize_skill(name: str) -> str:
    """Turn a skill name into a "comparison key".

    The key is lower-case and has no spaces, hyphens or underscores, so
    different ways of writing the same skill give the same key.
    Symbols are kept, so "C", "C++" and "C#" stay different.

    Input : a string.
    Output: the key.

    Examples:
        normalize_skill("Power BI")  -> "powerbi"
        normalize_skill("PowerBI")   -> "powerbi"
        normalize_skill("power-bi")  -> "powerbi"
        normalize_skill("C++")       -> "c++"

    This is the same rule as the SQL used to check the data:
        lower(regexp_replace(s, '[\\s\\-_]+', '', 'g'))
    """
    return re.sub(r"[\s\-_]+", "", name.lower())


def load_skill_lookup() -> dict:
    """Read every distinct skill name in the database and build a lookup dict.

    Input : nothing (uses `table` from .env).
    Output: dict {comparison key: [every spelling stored in the database]}.
            Example (illustrative):
                {
                    "powerbi": ["Power BI"],
                    "python":  ["Python"],
                    "mysql":   ["My SQL", "MySQL"],   # 2 spellings -> both are kept
                    "genai":   ["Gen AI", "GenAI"],
                    ...                               # ~2,600 entries
                }

    Why a list of spellings? The database stores some skills in two ways
    (e.g. "My SQL" and "MySQL"). If the dict kept only one, jobs that use the
    other spelling would be lost when we filter.

    It runs one small query each time, so call it once per question.
    """
    if not table:
        raise RuntimeError(
            "RAG_TABLE is not set. Add it to .env, e.g. RAG_TABLE=rag.vector_table"
        )

    # skill_names is a text[] column. UNNEST gives one row per skill, and
    # DISTINCT removes repeats. Example rows: ("Python",), ("Power BI",), ("PowerBI",)
    sql = f"SELECT DISTINCT s FROM {table}, UNNEST(skill_names) AS s WHERE s IS NOT NULL"
    with connection.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()

    lookup = {}
    for row in rows:
        name = row[0]                # e.g. "PowerBI"
        key = normalize_skill(name)  # e.g. "powerbi"
        if key not in lookup:
            lookup[key] = []         # first time we see this key: start an empty list
        lookup[key].append(name)     # -> {"powerbi": ["Power BI", "PowerBI"]}
    return lookup


def add_skill_to_form(skill: str, lookup: dict, form) -> None:
    """Put ONE skill written by Gemini into the form.

    Input : skill  - the text Gemini wrote, e.g. "power bi"
            lookup - the dict from load_skill_lookup()
            form   - the form object. It needs these lists:
                     form.skill_names and form.unmatched_skills.
                     form.skill_names must start EMPTY (do not put Gemini's
                     raw text there, this function fills it).
    Output: nothing is returned; the form is changed in place.

    Case 1: the skill exists in the database.
        All its spellings are added as ONE group to form.skill_names.
            add_skill_to_form("mysql", lookup, form)
            form.skill_names      -> [["My SQL", "MySQL"]]
        Different ways of writing the same skill give the same group, and a
        group is never added twice:
            "PowerBI" and "power bi" -> [["Power BI", "PowerBI"]]  (one group)

    Case 2: the skill is NOT in the database.
        It is added to form.unmatched_skills (once, even if written twice).
            add_skill_to_form("K8s", lookup, form)
            add_skill_to_form("k8s", lookup, form)
            form.unmatched_skills -> ["K8s"]

    Why a group? Later, in the SQL, one group means one required skill. A job
    matches a group if it has ANY spelling in it, and a job must match EVERY
    group. Example: [["My SQL", "MySQL"], ["Python"]] means
    "(My SQL or MySQL) and Python".
    """
    key = normalize_skill(skill)
    if key == "":
        return  # blank skill: ignore it

    if key in lookup:
        # list(...) makes a copy, so changing the form never changes the lookup.
        spellings = list(lookup[key])
        if spellings not in form.skill_names:
            form.skill_names.append(spellings)
    else:
        # Do not list the same unknown skill twice ("K8s" and "k8s" are the same),
        # so compare the comparison keys, not the raw text.
        already_listed = False
        for old_skill in form.unmatched_skills:
            if normalize_skill(old_skill) == key:
                already_listed = True
        if not already_listed:
            form.unmatched_skills.append(skill)


def move_unmatched_to_semantic(form) -> None:
    """Add the unmatched skills to form.semantic_queries, so they are not lost.

    A skill that is not in the database cannot be used as a filter, but the
    vector search can still find job descriptions that mention it.

    Input : the form (needs form.unmatched_skills and form.semantic_queries).
    Output: nothing is returned; form.semantic_queries is changed in place.
            Call it ONCE, after every skill went through add_skill_to_form().

    Case 1: there are already semantic queries.
        The skills are added at the end of EVERY query, because a condition
        stated by the user applies to every compared group.
            form.semantic_queries = ["Data Analyst role", "Data Engineer role"]
            form.unmatched_skills = ["K8s", "ML"]
            -> ["Data Analyst role (K8s, ML)", "Data Engineer role (K8s, ML)"]

    Case 2: there is no semantic query yet.
        One query is created. The text is Vietnamese ("requires skill ...")
        because most job descriptions in the data are Vietnamese.
            form.semantic_queries = []
            form.unmatched_skills = ["K8s"]
            -> ["yêu cầu kỹ năng K8s"]

    Case 3: there are no unmatched skills -> nothing changes.

    form.unmatched_skills is NOT emptied. It stays as a note, so the final
    answer can say the skill filter was only approximate.
    """
    if len(form.unmatched_skills) == 0:
        return

    skills_text = ", ".join(form.unmatched_skills)  # e.g. "K8s, ML"

    if len(form.semantic_queries) == 0:
        form.semantic_queries.append("yêu cầu kỹ năng " + skills_text)
        return

    new_queries = []
    for query in form.semantic_queries:
        new_queries.append(query + " (" + skills_text + ")")
    form.semantic_queries = new_queries