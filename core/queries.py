from django.db import connection
from datetime import date


def _compact_number(value):
    if value is None:
        return None

    value = float(value)

    if value >= 1_000_000:
        return f"{value / 1_000_000:g}M"

    if value >= 1_000:
        return f"{value / 1_000:g}K"

    return f"{value:g}"


def _format_salary(job):
    if not job["is_salary_disclosed"]:
        return "Negotiable"

    symbols = {
        "VND": "₫",
        "USD": "$",
        "EUR": "€",
        "GBP": "£",
    }

    currency = job.get("salary_currency") or ""
    symbol = symbols.get(currency, f"{currency} ")
    unit = (job.get("salary_unit_text") or "").lower()
    min_salary = _compact_number(job.get("min_salary"))
    max_salary = _compact_number(job.get("max_salary"))

    if min_salary and max_salary:
        salary = (
            f"{symbol}{min_salary}"
            if min_salary == max_salary
            else f"{symbol}{min_salary}–{max_salary}"
        )
    elif min_salary:
        salary = f"From {symbol}{min_salary}"
    elif max_salary:
        salary = f"Up to {symbol}{max_salary}"
    else:
        return "Negotiable"

    return f"{salary}/{unit}" if unit else salary


def _format_posted_date(posted_date):
    if posted_date is None:
        return "Posted date unavailable"

    days_ago = (date.today() - posted_date).days

    if days_ago == 0:
        return "Posted today"

    if days_ago == 1:
        return "Posted yesterday"

    if 1 < days_ago < 7:
        return f"Posted {days_ago} days ago"

    return posted_date.strftime("%d %b %Y")

def fetch_platforms():
        
    query = """
        SELECT DISTINCT
            platform_name::TEXT AS platform_name
        FROM main.platform
        ORDER BY platform_name::TEXT;
    """

    with connection.cursor() as cursor:
        cursor.execute(query)
        return [row[0] for row in cursor.fetchall()]


def fetch_jobs(limit=30, platform=None, sort="newest"):
    conditions = []
    params = []

    if platform:
        conditions.append("p.platform_name::TEXT = %s")
        params.append(platform)

    if sort == "past_7_days":
        conditions.append("d.full_date >= CURRENT_DATE - INTERVAL '6 days'")
    elif sort == "past_month":
        conditions.append("d.full_date >= CURRENT_DATE - INTERVAL '1 month'")

    where_clause = (
        f"WHERE {' AND '.join(conditions)}"
        if conditions
        else ""
    )

    order_by = (
        "d.full_date ASC, j.job_id ASC"
        if sort == "oldest"
        else "d.full_date DESC, j.job_id DESC"
    )
    
    
    query = f"""
        WITH city_data AS (
            SELECT
                bjc.job_id,
                ARRAY_AGG(
                    DISTINCT c.city_name::TEXT
                    ORDER BY c.city_name::TEXT
                ) AS cities
            FROM main.bridge_job_city AS bjc
            JOIN main.city AS c
                ON bjc.city_id = c.city_id
            GROUP BY bjc.job_id
        ),

        skill_cleaned AS (
            SELECT
                bjs.job_id,
                REGEXP_REPLACE(
                    BTRIM(s.skill_name),
                    '\s+',
                    ' ',
                    'g'
                ) AS skill_name
            FROM main.bridge_job_skill AS bjs
            JOIN main.skills AS s
                ON bjs.skill_id = s.skill_id
            WHERE NULLIF(BTRIM(s.skill_name), '') IS NOT NULL
        ),

        skill_deduplicated AS (
            SELECT
                job_id,
                LOWER(skill_name) AS skill_key,
                MIN(skill_name) AS skill_name
            FROM skill_cleaned
            GROUP BY
                job_id,
                LOWER(skill_name)
        ),

        skill_data AS (
            SELECT
                job_id,
                ARRAY_AGG(
                    skill_name
                    ORDER BY skill_name
                ) AS skills
            FROM skill_deduplicated
            GROUP BY job_id
        )

        SELECT
            j.job_id,
            j.title,
            j.job_url,
            p.platform_name::TEXT AS platform_name,
            j.employment_type::TEXT AS employment_type,
            j.seniority_level::TEXT AS seniority_level,
            j.work_type::TEXT AS work_type,
            j.min_salary,
            j.max_salary,
            j.is_salary_disclosed,
            j.salary_currency::TEXT AS salary_currency,
            j.salary_unit_text::TEXT AS salary_unit_text,
            j.min_months_of_experience,
            j.max_months_of_experience,
            d.full_date AS posted_date,
            c.company_name,
            c.company_logo_url,
            i.industry_name,
            i.industry_category::TEXT AS industry_category,
            COALESCE(cd.cities, ARRAY[]::TEXT[]) AS cities,
            COALESCE(sd.skills, ARRAY[]::TEXT[]) AS skills
        FROM main.job AS j
        JOIN main.date AS d
            ON j.posted_date_key = d.date_key
        JOIN main.company AS c
            ON j.company_id = c.company_id
        JOIN main.platform AS p
            ON j.platform_id = p.platform_id
        LEFT JOIN main.industry AS i
            ON j.industry_id = i.industry_id
        LEFT JOIN city_data AS cd
            ON j.job_id = cd.job_id
        LEFT JOIN skill_data AS sd
            ON j.job_id = sd.job_id
        {where_clause}
        ORDER BY {order_by}
        LIMIT %s;
    """

    params.append(limit)

    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column[0] for column in cursor.description]
        jobs = [
            dict(zip(columns, row))
            for row in cursor.fetchall()
        ]

    for job in jobs:
        skills = job.get("skills") or []
        job["display_skills"] = skills[:3]
        job["extra_skill_count"] = max(len(skills) - 3, 0)
        job["salary_display"] = _format_salary(job)
        job["posted_date_display"] = _format_posted_date(job.get("posted_date"))
    return jobs