from django.db import connection
from datetime import date
from django.utils.translation import gettext as _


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
        return _("Negotiable")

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
        return _("Negotiable")

    return f"{salary}/{unit}" if unit else salary

def _format_year_value(months):
    if months is None:
        return None

    years = months / 12

    if float(years).is_integer():
        return str(int(years))

    return f"{years:.1f}".rstrip("0").rstrip(".")


def _format_experience_range(min_months, max_months):
    if min_months is None and max_months is None:
        return _("Not specified")

    if min_months is None:
        min_months = max_months

    if max_months is None:
        max_months = min_months

    min_years = _format_year_value(min_months)
    max_years = _format_year_value(max_months)

    if min_years == max_years:
        if min_years == "1":
            return _("%(years)s year") % {"years": min_years}

        return _("%(years)s years") % {"years": min_years}

    return _("%(min_years)s – %(max_years)s years") % {
        "min_years": min_years,
        "max_years": max_years,
    }


def _format_posted_date(posted_date):
    if posted_date is None:
        return _("Posted date unavailable")

    days_ago = (date.today() - posted_date).days

    if days_ago == 0:
        return _("Posted today")

    if days_ago == 1:
        return _("Posted yesterday")

    if 1 < days_ago < 7:
        return _("Posted %(days)s days ago") % {"days": days_ago}

    return posted_date.strftime("%d/%m/%Y")

def _translate_job_labels(job):
    labels = {
        "Intern": _("Intern"),
        "Entry Level": _("Entry Level"),
        "Junior": _("Junior"),
        "Mid Level": _("Mid Level"),
        "Senior": _("Senior"),
        "Manager": _("Manager"),
        "Director": _("Director"),
        "Full-time": _("Full-time"),
        "Part-time": _("Part-time"),
        "Contract": _("Contract"),
        "Internship": _("Internship"),
        "Freelance": _("Freelance"),
        "On-site": _("On-site"),
        "Remote": _("Remote"),
        "Hybrid": _("Hybrid"),
    }

    for field in ("seniority_level", "employment_type", "work_type"):
        value = job.get(field)

        if value:
            job[field] = labels.get(value, value)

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


def fetch_seniority_levels():
    query = """
        SELECT DISTINCT seniority_level::TEXT
        FROM main.job
        WHERE seniority_level IS NOT NULL
        ORDER BY seniority_level::TEXT;
    """

    with connection.cursor() as cursor:
        cursor.execute(query)
        return [row[0] for row in cursor.fetchall()]


def fetch_cities():
    query = """
        SELECT city_name::TEXT
        FROM main.city
        ORDER BY
            CASE city_name::TEXT
                WHEN 'Hanoi' THEN 1
                WHEN 'Ho Chi Minh City' THEN 2
                WHEN 'Da Nang' THEN 3
                ELSE 4
            END,
            city_name::TEXT;
    """

    with connection.cursor() as cursor:
        cursor.execute(query)
        return [row[0] for row in cursor.fetchall()]

def fetch_keywords():
    query = """
        SELECT DISTINCT
            keyword::TEXT AS keyword
        FROM main.job
        WHERE keyword IS NOT NULL
        ORDER BY keyword::TEXT;
    """

    with connection.cursor() as cursor:
        cursor.execute(query)
        return [row[0] for row in cursor.fetchall()]

def fetch_jobs_last_updated():
    query = """
        SELECT MAX(inserted_at)
        FROM main.job;
    """

    with connection.cursor() as cursor:
        cursor.execute(query)
        return cursor.fetchone()[0]

def fetch_jobs(
    limit=30,
    offset=0,
    platform=None,
    sort="newest",
    keyword=None,
    seniority=None,
    experience=None,
    salary=None,
    location=None,
):
    conditions = []
    params = []

    if platform:
        conditions.append("p.platform_name::TEXT = %s")
        params.append(platform)

    if keyword:
        conditions.append("j.keyword::TEXT ILIKE %s")
        params.append(f"%{keyword}%")

    if seniority:
        conditions.append("j.seniority_level::TEXT = %s")
        params.append(seniority)

    if location:
        conditions.append("""
            EXISTS (
                SELECT 1
                FROM main.bridge_job_city AS filter_bjc
                JOIN main.city AS filter_city
                    ON filter_bjc.city_id = filter_city.city_id
                WHERE filter_bjc.job_id = j.job_id
                    AND filter_city.city_name::TEXT = %s
            )
        """)
        params.append(location)

    experience_months = """
        COALESCE(
            j.min_months_of_experience,
            j.max_months_of_experience
        )
    """

    experience_conditions = {
        "no_experience": f"{experience_months} = 0",
        "under_1_year": f"{experience_months} > 0 AND {experience_months} < 12",
        "1_2_years": f"{experience_months} >= 12 AND {experience_months} < 24",
        "2_3_years": f"{experience_months} >= 24 AND {experience_months} < 36",
        "3_5_years": f"{experience_months} >= 36 AND {experience_months} < 60",
        "5_plus_years": f"{experience_months} >= 60",
    }

    if experience in experience_conditions:
        conditions.append(experience_conditions[experience])

    salary_floor = "COALESCE(sn.min_monthly_vnd, sn.max_monthly_vnd)"
    salary_ceiling = "COALESCE(sn.max_monthly_vnd, sn.min_monthly_vnd)"

    salary_conditions = {
        "under_10m": f"{salary_floor} < 10000000",
        "10_20m": f"{salary_ceiling} >= 10000000 AND {salary_floor} < 20000000",
        "20_30m": f"{salary_ceiling} >= 20000000 AND {salary_floor} < 30000000",
        "30_50m": f"{salary_ceiling} >= 30000000 AND {salary_floor} < 50000000",
        "50m_plus": f"{salary_ceiling} >= 50000000",
    }

    if salary in salary_conditions:
        conditions.append(salary_conditions[salary])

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
                    '\\s+',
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
        ),

        salary_normalized AS (
            SELECT
                job_id,
                min_salary * currency_rate * unit_rate AS min_monthly_vnd,
                max_salary * currency_rate * unit_rate AS max_monthly_vnd
            FROM (
                SELECT
                    job_id,
                    min_salary,
                    max_salary,

                    CASE UPPER(COALESCE(salary_currency::TEXT, ''))
                        WHEN 'VND' THEN 1::NUMERIC
                        WHEN 'USD' THEN 26294::NUMERIC
                        WHEN 'EUR' THEN 30500::NUMERIC
                        WHEN 'GBP' THEN 35500::NUMERIC
                        ELSE NULL
                    END AS currency_rate,

                    CASE
                        WHEN LOWER(salary_unit_text::TEXT) IN ('hour', 'hourly')
                            THEN 160::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('day', 'daily')
                            THEN 22::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('week', 'weekly')
                            THEN 4.33::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('month', 'monthly')
                            THEN 1::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('year', 'yearly')
                            THEN 1.0 / 12
                        ELSE NULL
                    END AS unit_rate

                FROM main.job
                WHERE is_salary_disclosed IS TRUE
            ) AS salary_source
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
            due_date.full_date AS due_date,
            due_date.full_date - CURRENT_DATE AS days_until_due,
            c.company_name,
            c.company_logo_url,
            i.industry_name,
            i.industry_category::TEXT AS industry_category,
            COALESCE(cd.cities, ARRAY[]::TEXT[]) AS cities,
            COALESCE(sd.skills, ARRAY[]::TEXT[]) AS skills
        FROM main.job AS j
        JOIN main.date AS d
            ON j.posted_date_key = d.date_key
        LEFT JOIN main.date AS due_date
            ON j.due_date_key = due_date.date_key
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
        LEFT JOIN salary_normalized AS sn
            ON j.job_id = sn.job_id
        {where_clause}
        ORDER BY {order_by}
        LIMIT %s
        OFFSET %s;
    """

    params.extend([limit, offset])
    
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column[0] for column in cursor.description]
        jobs = [
            dict(zip(columns, row))
            for row in cursor.fetchall()
        ]

    for job in jobs:
        skills = job.get("skills") or []
        days_until_due = job.get("days_until_due")
        _translate_job_labels(job)

        job["display_skills"] = skills[:3]
        job["extra_skill_count"] = max(len(skills) - 3, 0)
        job["salary_display"] = _format_salary(job)
        job["posted_date_display"] = _format_posted_date(job.get("posted_date"))

        job["has_due_date_status"] = days_until_due is not None
        job["has_upcoming_due_date"] = days_until_due is not None and days_until_due >= 0
        job["is_due_soon"] = days_until_due is not None and 0 <= days_until_due <= 3
        job["is_overdue"] = days_until_due is not None and days_until_due < 0

    return jobs

def fetch_jobs_by_ids(job_ids):
    if not job_ids:
        return []

    query = """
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
        )

        SELECT
            j.job_id,
            j.title,
            j.job_url,
            j.employment_type::TEXT AS employment_type,
            j.seniority_level::TEXT AS seniority_level,
            j.work_type::TEXT AS work_type,
            j.min_salary,
            j.max_salary,
            j.is_salary_disclosed,
            j.salary_currency::TEXT AS salary_currency,
            j.salary_unit_text::TEXT AS salary_unit_text,
            d.full_date AS posted_date,
            due_date.full_date AS due_date,
            due_date.full_date - CURRENT_DATE AS days_until_due,
            p.platform_name::TEXT AS platform_name,
            c.company_name,
            c.company_logo_url,
            COALESCE(cd.cities, ARRAY[]::TEXT[]) AS cities
        FROM main.job AS j
        JOIN main.date AS d
            ON j.posted_date_key = d.date_key
        LEFT JOIN main.date AS due_date
            ON j.due_date_key = due_date.date_key
        JOIN main.platform AS p
            ON j.platform_id = p.platform_id
        JOIN main.company AS c
            ON j.company_id = c.company_id
        LEFT JOIN city_data AS cd
            ON j.job_id = cd.job_id
        WHERE j.job_id = ANY(%s);
    """

    with connection.cursor() as cursor:
        cursor.execute(query, [job_ids])
        columns = [column[0] for column in cursor.description]
        jobs = [dict(zip(columns, row)) for row in cursor.fetchall()]

    for job in jobs:
        days_until_due = job.get("days_until_due")
        _translate_job_labels(job)

        job["salary_display"] = _format_salary(job)
        job["posted_date_display"] = _format_posted_date(job.get("posted_date"))

        job["has_due_date_status"] = days_until_due is not None
        job["has_upcoming_due_date"] = days_until_due is not None and days_until_due >= 0
        job["is_due_soon"] = days_until_due is not None and 0 <= days_until_due <= 3
        job["is_overdue"] = days_until_due is not None and days_until_due < 0

    return jobs



def fetch_job_detail(job_id):
    query = """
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
                    '\\s+',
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
            j.keyword::TEXT AS keyword,
            j.employment_type::TEXT AS employment_type,
            j.seniority_level::TEXT AS seniority_level,
            j.education_level::TEXT AS education_level,
            j.work_type::TEXT AS work_type,
            j.min_salary,
            j.max_salary,
            j.is_salary_disclosed,
            j.salary_currency::TEXT AS salary_currency,
            j.salary_unit_text::TEXT AS salary_unit_text,
            j.min_months_of_experience,
            j.max_months_of_experience,

            d.full_date AS posted_date,
            due_date.full_date AS due_date,

            p.platform_name::TEXT AS platform_name,

            c.company_name,
            c.company_logo_url,

            i.industry_name,
            i.industry_category::TEXT AS industry_category,

            jd.job_description,
            jd.benefits,

            COALESCE(cd.cities, ARRAY[]::TEXT[]) AS cities,
            COALESCE(sd.skills, ARRAY[]::TEXT[]) AS skills

        FROM main.job AS j

        JOIN main.date AS d
            ON j.posted_date_key = d.date_key

        LEFT JOIN main.date AS due_date
            ON j.due_date_key = due_date.date_key

        JOIN main.platform AS p
            ON j.platform_id = p.platform_id

        JOIN main.company AS c
            ON j.company_id = c.company_id

        LEFT JOIN main.industry AS i
            ON j.industry_id = i.industry_id

        LEFT JOIN main.job_details AS jd
            ON j.job_id = jd.job_id

        LEFT JOIN city_data AS cd
            ON j.job_id = cd.job_id

        LEFT JOIN skill_data AS sd
            ON j.job_id = sd.job_id

        WHERE j.job_id = %s
        LIMIT 1;
    """

    with connection.cursor() as cursor:
        cursor.execute(query, [job_id])
        row = cursor.fetchone()

        if row is None:
            return None

        columns = [column[0] for column in cursor.description]
        job = dict(zip(columns, row))

    _translate_job_labels(job)

    job["salary_display"] = _format_salary(job)
    job["posted_date_display"] = _format_posted_date(job.get("posted_date"))
    job["experience_display"] = _format_experience_range(
        job.get("min_months_of_experience"),
        job.get("max_months_of_experience"),
    )

    return job


def fetch_next_jobs(job_id, limit=4):
    query = """
        WITH current_job AS (
            SELECT
                j.job_id,
                d.full_date AS posted_date
            FROM main.job AS j
            JOIN main.date AS d
                ON j.posted_date_key = d.date_key
            WHERE j.job_id = %s
        ),

        city_data AS (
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
        )

        SELECT
            j.job_id,
            j.title,
            j.job_url,
            j.employment_type::TEXT AS employment_type,
            j.seniority_level::TEXT AS seniority_level,
            j.work_type::TEXT AS work_type,
            j.min_salary,
            j.max_salary,
            j.is_salary_disclosed,
            j.salary_currency::TEXT AS salary_currency,
            j.salary_unit_text::TEXT AS salary_unit_text,
            d.full_date AS posted_date,
            p.platform_name::TEXT AS platform_name,
            c.company_name,
            c.company_logo_url,
            COALESCE(cd.cities, ARRAY[]::TEXT[]) AS cities

        FROM main.job AS j

        JOIN main.date AS d
            ON j.posted_date_key = d.date_key

        JOIN current_job AS current
            ON (
                d.full_date < current.posted_date
                OR (
                    d.full_date = current.posted_date
                    AND j.job_id < current.job_id
                )
            )

        JOIN main.platform AS p
            ON j.platform_id = p.platform_id

        JOIN main.company AS c
            ON j.company_id = c.company_id

        LEFT JOIN city_data AS cd
            ON j.job_id = cd.job_id

        ORDER BY
            d.full_date DESC,
            j.job_id DESC

        LIMIT %s;
    """

    with connection.cursor() as cursor:
        cursor.execute(query, [job_id, limit])
        columns = [column[0] for column in cursor.description]

        jobs = [
            dict(zip(columns, row))
            for row in cursor.fetchall()
        ]

    for job in jobs:
        _translate_job_labels(job)

        job["salary_display"] = _format_salary(job)
        job["posted_date_display"] = _format_posted_date(
            job.get("posted_date")
        )

    return jobs

def count_jobs(
    platform=None,
    sort="newest",
    keyword=None,
    seniority=None,
    experience=None,
    salary=None,
    location=None,
):
    conditions = []
    params = []

    if platform:
        conditions.append("p.platform_name::TEXT = %s")
        params.append(platform)

    if keyword:
        conditions.append("j.keyword::TEXT ILIKE %s")
        params.append(f"%{keyword}%")

    if seniority:
        conditions.append("j.seniority_level::TEXT = %s")
        params.append(seniority)

    if location:
        conditions.append("""
            EXISTS (
                SELECT 1
                FROM main.bridge_job_city AS filter_bjc
                JOIN main.city AS filter_city
                    ON filter_bjc.city_id = filter_city.city_id
                WHERE filter_bjc.job_id = j.job_id
                    AND filter_city.city_name::TEXT = %s
            )
        """)
        params.append(location)

    experience_months = """
        COALESCE(
            j.min_months_of_experience,
            j.max_months_of_experience
        )
    """

    experience_conditions = {
        "no_experience": f"{experience_months} = 0",
        "under_1_year": f"{experience_months} > 0 AND {experience_months} < 12",
        "1_2_years": f"{experience_months} >= 12 AND {experience_months} < 24",
        "2_3_years": f"{experience_months} >= 24 AND {experience_months} < 36",
        "3_5_years": f"{experience_months} >= 36 AND {experience_months} < 60",
        "5_plus_years": f"{experience_months} >= 60",
    }

    if experience in experience_conditions:
        conditions.append(experience_conditions[experience])

    salary_floor = "COALESCE(sn.min_monthly_vnd, sn.max_monthly_vnd)"
    salary_ceiling = "COALESCE(sn.max_monthly_vnd, sn.min_monthly_vnd)"

    salary_conditions = {
        "under_10m": f"{salary_floor} < 10000000",
        "10_20m": f"{salary_ceiling} >= 10000000 AND {salary_floor} < 20000000",
        "20_30m": f"{salary_ceiling} >= 20000000 AND {salary_floor} < 30000000",
        "30_50m": f"{salary_ceiling} >= 30000000 AND {salary_floor} < 50000000",
        "50m_plus": f"{salary_ceiling} >= 50000000",
    }

    if salary in salary_conditions:
        conditions.append(salary_conditions[salary])

    if sort == "past_7_days":
        conditions.append("d.full_date >= CURRENT_DATE - INTERVAL '6 days'")
    elif sort == "past_month":
        conditions.append("d.full_date >= CURRENT_DATE - INTERVAL '1 month'")

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    query = f"""
        WITH salary_normalized AS (
            SELECT
                job_id,
                min_salary * currency_rate * unit_rate AS min_monthly_vnd,
                max_salary * currency_rate * unit_rate AS max_monthly_vnd
            FROM (
                SELECT
                    job_id,
                    min_salary,
                    max_salary,

                    CASE UPPER(COALESCE(salary_currency::TEXT, ''))
                        WHEN 'VND' THEN 1::NUMERIC
                        WHEN 'USD' THEN 26294::NUMERIC
                        WHEN 'EUR' THEN 30500::NUMERIC
                        WHEN 'GBP' THEN 35500::NUMERIC
                        ELSE NULL
                    END AS currency_rate,

                    CASE
                        WHEN LOWER(salary_unit_text::TEXT) IN ('hour', 'hourly')
                            THEN 160::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('day', 'daily')
                            THEN 22::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('week', 'weekly')
                            THEN 4.33::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('month', 'monthly')
                            THEN 1::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('year', 'yearly')
                            THEN 1.0 / 12
                        ELSE NULL
                    END AS unit_rate

                FROM main.job
                WHERE is_salary_disclosed IS TRUE
            ) AS salary_source
        )

        SELECT COUNT(DISTINCT j.job_id)
        FROM main.job AS j
        JOIN main.date AS d
            ON j.posted_date_key = d.date_key
        JOIN main.platform AS p
            ON j.platform_id = p.platform_id
        LEFT JOIN salary_normalized AS sn
            ON j.job_id = sn.job_id
        {where_clause};
    """

    with connection.cursor() as cursor:
        cursor.execute(query, params)
        return cursor.fetchone()[0]
    
def search_jobs_for_jarvis(keyword=None, city=None, seniority=None, limit=5):
    conditions = []
    params = []
    limit = max(1, min(int(limit), 10))

    if keyword:
        keyword_value = f"%{keyword.strip()}%"
        conditions.append("""
            (
                j.title ILIKE %s
                OR j.keyword::TEXT ILIKE %s
            )
        """)
        params.extend([keyword_value, keyword_value])

    if city:
        conditions.append("""
            EXISTS (
                SELECT 1
                FROM main.bridge_job_city AS filter_bjc
                JOIN main.city AS filter_city
                    ON filter_bjc.city_id = filter_city.city_id
                WHERE filter_bjc.job_id = j.job_id
                    AND filter_city.city_name::TEXT ILIKE %s
            )
        """)
        params.append(city.strip())

    if seniority:
        conditions.append("j.seniority_level::TEXT ILIKE %s")
        params.append(seniority.strip())

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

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
        )

        SELECT
            j.job_id,
            j.title,
            j.job_url,
            c.company_name,
            COALESCE(cd.cities, ARRAY[]::TEXT[]) AS cities,
            j.seniority_level::TEXT AS seniority_level,
            d.full_date AS posted_date
        FROM main.job AS j
        JOIN main.date AS d
            ON j.posted_date_key = d.date_key
        JOIN main.company AS c
            ON j.company_id = c.company_id
        LEFT JOIN city_data AS cd
            ON j.job_id = cd.job_id
        {where_clause}
        ORDER BY
            d.full_date DESC,
            j.job_id DESC
        LIMIT %s;
    """

    params.append(limit)

    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column[0] for column in cursor.description]
        jobs = [dict(zip(columns, row)) for row in cursor.fetchall()]

    for job in jobs:
        job["posted_date"] = job["posted_date"].isoformat()
        job["detail_url"] = f"/jobs/{job['job_id']}/"

    return jobs

def count_jobs_for_jarvis(keyword=None, city=None, seniority=None):
    conditions = []
    params = []

    if keyword:
        keyword_value = f"%{keyword.strip()}%"
        conditions.append("""
            (
                j.title ILIKE %s
                OR j.keyword::TEXT ILIKE %s
            )
        """)
        params.extend([keyword_value, keyword_value])

    if city:
        conditions.append("""
            EXISTS (
                SELECT 1
                FROM main.bridge_job_city AS filter_bjc
                JOIN main.city AS filter_city
                    ON filter_bjc.city_id = filter_city.city_id
                WHERE filter_bjc.job_id = j.job_id
                    AND filter_city.city_name::TEXT ILIKE %s
            )
        """)
        params.append(city.strip())

    if seniority:
        conditions.append("j.seniority_level::TEXT ILIKE %s")
        params.append(seniority.strip())

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    query = f"""
        SELECT COUNT(DISTINCT j.job_id)
        FROM main.job AS j
        {where_clause};
    """

    with connection.cursor() as cursor:
        cursor.execute(query, params)
        return cursor.fetchone()[0]
    
def get_salary_statistics_for_jarvis(keyword=None, city=None, seniority=None):
    conditions = [
        "j.is_salary_disclosed IS TRUE",
        "(sn.min_monthly_vnd IS NOT NULL OR sn.max_monthly_vnd IS NOT NULL)",
    ]
    params = []

    if keyword:
        keyword_value = f"%{keyword.strip()}%"
        conditions.append("""
            (
                j.title ILIKE %s
                OR j.keyword::TEXT ILIKE %s
            )
        """)
        params.extend([keyword_value, keyword_value])

    if city:
        conditions.append("""
            EXISTS (
                SELECT 1
                FROM main.bridge_job_city AS filter_bjc
                JOIN main.city AS filter_city
                    ON filter_bjc.city_id = filter_city.city_id
                WHERE filter_bjc.job_id = j.job_id
                    AND filter_city.city_name::TEXT ILIKE %s
            )
        """)
        params.append(city.strip())

    if seniority:
        conditions.append("j.seniority_level::TEXT ILIKE %s")
        params.append(seniority.strip())

    query = f"""
        WITH salary_normalized AS (
            SELECT
                job_id,
                min_salary * currency_rate * unit_rate AS min_monthly_vnd,
                max_salary * currency_rate * unit_rate AS max_monthly_vnd
            FROM (
                SELECT
                    job_id,
                    min_salary,
                    max_salary,
                    CASE UPPER(COALESCE(salary_currency::TEXT, ''))
                        WHEN 'VND' THEN 1::NUMERIC
                        WHEN 'USD' THEN 26294::NUMERIC
                        WHEN 'EUR' THEN 30500::NUMERIC
                        WHEN 'GBP' THEN 35500::NUMERIC
                        ELSE NULL
                    END AS currency_rate,
                    CASE
                        WHEN LOWER(salary_unit_text::TEXT) IN ('hour', 'hourly')
                            THEN 160::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('day', 'daily')
                            THEN 22::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('week', 'weekly')
                            THEN 4.33::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('month', 'monthly')
                            THEN 1::NUMERIC
                        WHEN LOWER(salary_unit_text::TEXT) IN ('year', 'yearly')
                            THEN 1.0 / 12
                        ELSE NULL
                    END AS unit_rate
                FROM main.job
                WHERE is_salary_disclosed IS TRUE
            ) AS salary_source
        ),

        salary_data AS (
            SELECT
                j.job_id,
                sn.min_monthly_vnd,
                sn.max_monthly_vnd,
                (
                    COALESCE(sn.min_monthly_vnd, sn.max_monthly_vnd)
                    + COALESCE(sn.max_monthly_vnd, sn.min_monthly_vnd)
                ) / 2 AS midpoint_monthly_vnd
            FROM main.job AS j
            JOIN salary_normalized AS sn
                ON j.job_id = sn.job_id
            WHERE {" AND ".join(conditions)}
        )

        SELECT
            COUNT(DISTINCT job_id) AS disclosed_job_count,
            ROUND(AVG(min_monthly_vnd)) AS avg_min_monthly_vnd,
            ROUND(AVG(max_monthly_vnd)) AS avg_max_monthly_vnd,
            ROUND((
                PERCENTILE_CONT(0.5)
                WITHIN GROUP (ORDER BY midpoint_monthly_vnd)
            )::NUMERIC) AS median_monthly_vnd
        FROM salary_data;
    """

    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column[0] for column in cursor.description]
        result = dict(zip(columns, cursor.fetchone()))

    return {
        key: int(value) if value is not None else None
        for key, value in result.items()
    }


def get_top_skills_for_jarvis(keyword=None, city=None, seniority=None, limit=10):
    conditions = []
    params = []
    limit = max(1, min(int(limit), 20))

    if keyword:
        keyword_value = f"%{keyword.strip()}%"
        conditions.append("""
            (
                j.title ILIKE %s
                OR j.keyword::TEXT ILIKE %s
            )
        """)
        params.extend([keyword_value, keyword_value])

    if city:
        conditions.append("""
            EXISTS (
                SELECT 1
                FROM main.bridge_job_city AS filter_bjc
                JOIN main.city AS filter_city
                    ON filter_bjc.city_id = filter_city.city_id
                WHERE filter_bjc.job_id = j.job_id
                    AND filter_city.city_name::TEXT ILIKE %s
            )
        """)
        params.append(city.strip())

    if seniority:
        conditions.append("j.seniority_level::TEXT ILIKE %s")
        params.append(seniority.strip())

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    query = f"""
        WITH filtered_jobs AS (
            SELECT DISTINCT j.job_id
            FROM main.job AS j
            {where_clause}
        ),

        skill_cleaned AS (
            SELECT
                fj.job_id,
                LOWER(
                    REGEXP_REPLACE(BTRIM(s.skill_name), '\\s+', ' ', 'g')
                ) AS skill_key,
                REGEXP_REPLACE(
                    BTRIM(s.skill_name),
                    '\\s+',
                    ' ',
                    'g'
                ) AS skill_name
            FROM filtered_jobs AS fj
            JOIN main.bridge_job_skill AS bjs
                ON fj.job_id = bjs.job_id
            JOIN main.skills AS s
                ON bjs.skill_id = s.skill_id
            WHERE NULLIF(BTRIM(s.skill_name), '') IS NOT NULL
        ),

        skill_deduplicated AS (
            SELECT
                job_id,
                skill_key,
                MIN(skill_name) AS skill_name
            FROM skill_cleaned
            GROUP BY
                job_id,
                skill_key
        )

        SELECT
            MIN(skill_name) AS skill_name,
            COUNT(DISTINCT job_id) AS job_count
        FROM skill_deduplicated
        GROUP BY skill_key
        ORDER BY
            job_count DESC,
            skill_name
        LIMIT %s;
    """

    params.append(limit)

    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column[0] for column in cursor.description]
        skills = [dict(zip(columns, row)) for row in cursor.fetchall()]

    for skill in skills:
        skill["job_count"] = int(skill["job_count"])

    return skills