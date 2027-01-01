"""Numbers behind the charts of the dashboard page.

Every filter value comes from the URL, so it is checked against the values that exist in the
database (clean_filters) and only ever reaches SQL as a parameter.
"""
import hashlib
from datetime import date, timedelta
from statistics import median, quantiles

from django.core.cache import cache
from django.db import connection
from django.utils.translation import gettext as _

CACHE_SECONDS = 600
TREND_MONTHS = 6
TOP_INDUSTRIES = 6

# The same monthly range in VND is used by the two charts that show how salaries are spread:
# outside it are typing mistakes (1 USD, 850 VND) and posts with several salaries in one.
SALARY_MIN, SALARY_MAX = 3_000_000, 300_000_000
SALARY_BUCKETS = (
    ("< 10M", 10_000_000),
    ("10–20M", 20_000_000),
    ("20–30M", 30_000_000),
    ("30–45M", 45_000_000),
    ("45–60M", 60_000_000),
    ("60–80M", 80_000_000),
    ("80M+", None),
)

SENIORITY_ORDER = ["Intern", "Junior", "Mid Level", "Senior", "Manager"]
WORK_TYPE_ORDER = ["On-site", "Hybrid", "Remote"]
# Keywords with a line of their own; the small ones are added up as "Others".
MAIN_KEYWORDS = [
    "Data Analytics", "Data Engineering", "Data Science", "AI Specialist", "Business Intelligence",
]
OTHERS = "Others"
PROFICIENCY_LEVELS = ["Basic", "Intermediate", "Advanced", "Expert", "Nice to have", "Not mentioned"]

# filter name in the URL -> column of main.job / main.industry (city is a separate table)
FILTER_COLUMNS = {
    "keyword": "j.keyword",
    "work_type": "j.work_type",
    "seniority": "j.seniority_level",
    "industry": "i.industry_category",
    "education": "j.education_level",
}
FILTERS = ["keyword", "city", "work_type", "seniority", "industry", "education"]


def _monthly_vnd(column):
    """SQL for a salary column as VND per month. Amounts above 1,000,000 are VND whatever the label says."""
    return f"""(
        j.{column}::NUMERIC
        * CASE
            WHEN j.salary_currency = 'VND' OR j.{column} > 1000000 THEN 1
            WHEN j.salary_currency = 'EUR' THEN 30500
            WHEN j.salary_currency = 'GBP' THEN 35500
            ELSE 26294
        END
        * CASE LOWER(j.salary_unit_text)
            WHEN 'hour' THEN 160
            WHEN 'day' THEN 22
            WHEN 'week' THEN 4.33
            WHEN 'month' THEN 1
            WHEN 'year' THEN 1.0 / 12
        END
    )"""


def _rows(query, params):
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


def _jobs_cte(filters, date_from=None, date_to=None):
    """The filtered jobs, one row per job, and the parameters of that SQL."""
    conditions, params = ["TRUE"], []

    for name, column in FILTER_COLUMNS.items():
        if filters.get(name):
            conditions.append(f"{column} = ANY(%s)")
            params.append(list(filters[name]))

    if filters.get("city"):
        # EXISTS, not a join: a job in two cities must still be counted once.
        conditions.append("""EXISTS (
            SELECT 1
            FROM main.bridge_job_city AS b
            JOIN main.city AS c ON c.city_id = b.city_id
            WHERE b.job_id = j.job_id AND c.city_name = ANY(%s)
        )""")
        params.append(list(filters["city"]))

    if date_from:
        conditions.append("d.full_date >= %s")
        params.append(date_from)
    if date_to:
        conditions.append("d.full_date <= %s")
        params.append(date_to)

    return f"""jobs AS MATERIALIZED (
        SELECT
            j.job_id, j.keyword, j.seniority_level, j.work_type, j.education_level,
            i.industry_category, d.full_date, DATE_TRUNC('month', d.full_date)::DATE AS month,
            j.is_salary_disclosed,
            {_monthly_vnd("min_salary")} AS min_vnd,
            {_monthly_vnd("max_salary")} AS max_vnd,
            j.min_months_of_experience AS min_exp,
            j.max_months_of_experience AS max_exp
        FROM main.job AS j
        JOIN main.date AS d ON d.date_key = j.posted_date_key
        JOIN main.industry AS i ON i.industry_id = j.industry_id
        WHERE {" AND ".join(conditions)}
    )""", params


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def fetch_filter_options():
    """The values each filter offers, the months that have jobs (newest first) and the last day that has one."""
    options = cache.get("dashboard:options")
    if options:
        return options

    found = {name: [] for name in FILTERS}
    union = " UNION ALL ".join(
        f"SELECT '{name}' AS name, {column}::TEXT AS value, COUNT(*) AS jobs "
        "FROM main.job AS j JOIN main.industry AS i ON i.industry_id = j.industry_id GROUP BY 2"
        for name, column in FILTER_COLUMNS.items()
    )
    rows = _rows(f"""
        SELECT name, value FROM (
            {union}
            UNION ALL
            SELECT 'city', c.city_name::TEXT, COUNT(*)
            FROM main.bridge_job_city AS b
            JOIN main.city AS c ON c.city_id = b.city_id
            GROUP BY 2
        ) AS options
        WHERE value IS NOT NULL
        ORDER BY name, jobs DESC, value
    """, [])
    for row in rows:
        found[row["name"]].append(row["value"])
    for name, order in (("seniority", SENIORITY_ORDER), ("work_type", WORK_TYPE_ORDER)):
        found[name].sort(key=lambda value: order.index(value) if value in order else len(order))
    found["keyword"].sort(key=lambda value: value == OTHERS)

    months = _rows("""
        SELECT DATE_TRUNC('month', d.full_date)::DATE AS month, COUNT(*) AS jobs,
               MAX(d.full_date) AS last_date
        FROM main.job AS j
        JOIN main.date AS d ON d.date_key = j.posted_date_key
        GROUP BY 1
        ORDER BY 1 DESC
    """, [])
    last_date = months[0]["last_date"] if months else None

    options = {
        "filters": found,
        "months": [(row["month"], row["jobs"]) for row in months],
        "last_date": last_date,
    }
    if last_date:
        cache.set("dashboard:options", options, CACHE_SECONDS)
    return options


def _clean_date(value):
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return None


def clean_filters(query, options):
    """Keep only values the database knows; anything else in the URL is ignored."""
    filters = {}
    for name in FILTERS:
        asked = set(query.getlist(name))
        filters[name] = [value for value in options["filters"][name] if value in asked]
    return filters, _clean_date(query.get("from")), _clean_date(query.get("to"))


def value_labels():
    """Names shown for the database values; values that are not listed are shown as they are."""
    return {
        "Intern": _("Intern"),
        "Junior": _("Junior"),
        "Mid Level": _("Mid Level"),
        "Senior": _("Senior"),
        "Manager": _("Manager"),
        "On-site": _("On-site"),
        "Hybrid": _("Hybrid"),
        "Remote": _("Remote"),
        "Others": _("Others"),
        "Not Required": _("Not required"),
        "High School": _("High school"),
        "Associate Degree": _("Associate degree"),
        "Bachelor's Degree": _("Bachelor's degree"),
        "Master's Degree": _("Master's degree"),
        "Doctorate": _("Doctorate"),
        "Information Technology & Telecommunications": _("IT & Telecom"),
        "Finance & Banking": _("Finance & Banking"),
        "Retail & Consumer Goods": _("Retail & Consumer"),
        "Healthcare & Life Sciences": _("Healthcare"),
        "Manufacturing & Production": _("Manufacturing"),
        "Logistics & Supply Chain": _("Logistics"),
        "Education & Training": _("Education & Training"),
        "Real Estate & Construction": _("Real Estate"),
        "Media, Entertainment & Marketing": _("Media & Marketing"),
        "Business Services & Consulting": _("Business Services"),
        "Energy, Resources & Utilities": _("Energy & Utilities"),
        "Hospitality, Travel & Tourism": _("Hospitality & Travel"),
        "Uncategorized / Others": _("Uncategorized"),
    }


def shown_date(query, options):
    """The day the overview goes up to: the last day of the month in the URL, or the last day with jobs."""
    last_date = options["last_date"]
    asked = _clean_date(f"{query.get('month', '')}-01")
    if asked is None or asked not in [month for month, _ in options["months"]]:
        return last_date
    return min(_add_months(asked, 1) - timedelta(days=1), last_date)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _add_months(month, count):
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def _change(current, previous):
    if current is None or not previous:
        return None
    return round(float(current - previous) * 100 / float(previous), 1)


def _number(value):
    return None if value is None else round(float(value))


def _line_names(filters):
    """Lines of the trend charts -> the keywords each one adds up."""
    if filters.get("keyword"):
        return {keyword: [keyword] for keyword in filters["keyword"]}
    return {**{keyword: [keyword] for keyword in MAIN_KEYWORDS}, OTHERS: None}


def _line_of(keyword, lines):
    return keyword if keyword in lines else OTHERS


def fold_industries(counts):
    """[(category, number), ...] -> the biggest ones, the rest in one last row with category None."""
    ranked = sorted(counts, key=lambda item: (-item[1], item[0]))
    top, rest = ranked[:TOP_INDUSTRIES], ranked[TOP_INDUSTRIES:]
    if len(rest) == 1:
        return [*top, *rest], []
    return top, [category for category, _ in rest]


def box_stats(values):
    """Quartiles, whiskers (the last values within 1.5 x the box) and the values beyond them."""
    values = sorted(values)
    if not values:
        return None
    if len(values) == 1:
        low_quartile = middle = high_quartile = values[0]
    else:
        low_quartile, middle, high_quartile = quantiles(values, n=4, method="inclusive")
    reach = 1.5 * (high_quartile - low_quartile)
    inside = [value for value in values if low_quartile - reach <= value <= high_quartile + reach]
    return {
        "box": [round(x) for x in (inside[0], low_quartile, middle, high_quartile, inside[-1])],
        "outliers": [round(value) for value in values if value < inside[0] or value > inside[-1]],
        "jobs": len(values),
    }


def salary_buckets(salaries):
    counts = [0] * len(SALARY_BUCKETS)
    for salary in salaries:
        for index, (_, limit) in enumerate(SALARY_BUCKETS):
            if limit is None or salary < limit:
                counts[index] += 1
                break
    total = sum(counts) or 1
    return [
        {"label": label, "jobs": count, "pct": round(count * 100 / total, 1)}
        for (label, _), count in zip(SALARY_BUCKETS, counts)
    ]


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

def build_overview(filters, last_date):
    """Everything here is about the month of last_date, except the trend and the experience."""
    month = last_date.replace(day=1)
    previous = _add_months(month, -1)
    first = _add_months(month, 1 - TREND_MONTHS)
    # A month that is still running is compared with the same days of the month before.
    month_is_over = _add_months(month, 1).toordinal() - last_date.toordinal() == 1
    compared_days = 31 if month_is_over else last_date.day
    jobs, params = _jobs_cte(filters)

    totals = _rows(f"""
        WITH {jobs}
        SELECT
            COUNT(*) FILTER (WHERE month = %s) AS jobs,
            COUNT(*) FILTER (WHERE month = %s AND EXTRACT(DAY FROM full_date) <= %s) AS jobs_before,
            PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY min_vnd) FILTER (WHERE month = %s) AS min_salary,
            PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY min_vnd) FILTER (WHERE month = %s) AS min_before,
            PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY max_vnd) FILTER (WHERE month = %s) AS max_salary,
            PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY max_vnd) FILTER (WHERE month = %s) AS max_before,
            AVG(min_exp) FILTER (WHERE min_exp IS NOT NULL AND max_exp IS NOT NULL) AS min_exp,
            AVG(max_exp) FILTER (WHERE min_exp IS NOT NULL AND max_exp IS NOT NULL) AS max_exp
        FROM jobs
    """, [*params, month, previous, compared_days, month, previous, month, previous])[0]

    lines = _line_names(filters)
    months = [_add_months(first, index) for index in range(TREND_MONTHS)]
    trend = {name: [0] * TREND_MONTHS for name in lines}
    for row in _rows(f"""
        WITH {jobs}
        SELECT month, keyword, COUNT(*) AS jobs
        FROM jobs WHERE month BETWEEN %s AND %s
        GROUP BY month, keyword
    """, [*params, first, month]):
        trend[_line_of(row["keyword"], lines)][months.index(row["month"])] += row["jobs"]

    groups = {"seniority_level": {}, "work_type": {}, "education_level": {}, "industry_category": {}}
    union = " UNION ALL ".join(
        f"SELECT '{column}' AS name, {column}::TEXT AS value, COUNT(*) AS jobs "
        f"FROM jobs WHERE month = (SELECT month FROM shown) GROUP BY {column}"
        for column in groups
    )
    for row in _rows(f"WITH {jobs}, shown AS (SELECT %s::DATE AS month) {union}", [*params, month]):
        groups[row["name"]][row["value"]] = row["jobs"]

    cities = _rows(f"""
        WITH {jobs}
        SELECT c.city_name::TEXT AS name, COUNT(DISTINCT jobs.job_id) AS jobs
        FROM jobs
        JOIN main.bridge_job_city AS b ON b.job_id = jobs.job_id
        JOIN main.city AS c ON c.city_id = b.city_id
        WHERE jobs.month = %s
        GROUP BY 1
        ORDER BY 2 DESC, 1
    """, [*params, month])
    if filters.get("city"):
        # The chosen cities only, not the other cities of the same jobs.
        cities = [row for row in cities if row["name"] in filters["city"]]

    top, rest = fold_industries(groups["industry_category"].items())
    industries = [{"name": name, "jobs": count} for name, count in top]
    if rest:
        industries.append({
            "name": None, "values": rest,
            "jobs": sum(groups["industry_category"][name] for name in rest),
        })

    def in_order(column, order):
        counts = groups[column]
        return [{"name": name, "jobs": counts[name]} for name in order if name in counts]

    return {
        "month": month.isoformat(),
        "last_date": last_date.isoformat(),
        "month_is_over": month_is_over,
        "cards": {
            "jobs": {"value": totals["jobs"], "before": totals["jobs_before"],
                     "change": _change(totals["jobs"], totals["jobs_before"])},
            "min_salary": {"value": _number(totals["min_salary"]), "before": _number(totals["min_before"]),
                           "change": _change(totals["min_salary"], totals["min_before"])},
            "max_salary": {"value": _number(totals["max_salary"]), "before": _number(totals["max_before"]),
                           "change": _change(totals["max_salary"], totals["max_before"])},
            "experience": None if totals["min_exp"] is None else [
                _number(totals["min_exp"] / 12), _number(totals["max_exp"] / 12)],
        },
        "months": [item.isoformat() for item in months],
        "trend": [{"name": name, "values": values} for name, values in trend.items()],
        "seniority": in_order("seniority_level", SENIORITY_ORDER),
        "work_type": in_order("work_type", WORK_TYPE_ORDER),
        "education": sorted(
            ({"name": name, "jobs": count} for name, count in groups["education_level"].items()),
            key=lambda item: -item["jobs"]),
        "industry": industries,
        "city": cities,
    }


# ---------------------------------------------------------------------------
# Salary and skills
# ---------------------------------------------------------------------------

def build_salary(filters, date_from, date_to, last_date):
    jobs, params = _jobs_cte(filters, date_from, date_to)

    counts = _rows(f"""
        WITH {jobs}
        SELECT
            COUNT(*) AS jobs,
            COUNT(*) FILTER (WHERE is_salary_disclosed) AS disclosed,
            (SELECT COUNT(DISTINCT (b.job_id, b.skill_id))
             FROM main.bridge_job_skill AS b JOIN jobs ON jobs.job_id = b.job_id) AS job_skills
        FROM jobs
    """, params)[0]

    # Jobs with both ends of the salary; their middle stands for the job.
    salaries = _rows(f"""
        WITH {jobs}
        SELECT month, keyword, seniority_level, industry_category, (min_vnd + max_vnd) / 2 AS salary
        FROM jobs
        WHERE min_vnd IS NOT NULL AND max_vnd IS NOT NULL
    """, params)

    skills = _rows(f"""
        WITH {jobs}
        SELECT MODE() WITHIN GROUP (ORDER BY BTRIM(s.skill_name)) AS name,
               COUNT(DISTINCT b.job_id) AS jobs
        FROM jobs
        JOIN main.bridge_job_skill AS b ON b.job_id = jobs.job_id
        JOIN main.skills AS s ON s.skill_id = b.skill_id
        WHERE BTRIM(s.skill_name) <> ''
        GROUP BY LOWER(BTRIM(s.skill_name))
        ORDER BY 2 DESC, 1
        LIMIT 10
    """, params)

    levels = ", ".join(
        "ROUND(100.0 * COUNT(*) FILTER (WHERE level = %s) / COUNT(*), 1)" for _ in PROFICIENCY_LEVELS)
    proficiency = _rows(f"""
        WITH {jobs}, job_levels AS (
            SELECT DISTINCT b.job_id, s.skill_category::TEXT AS name,
                   LOWER(BTRIM(b.proficiency_level)) AS level
            FROM jobs
            JOIN main.bridge_job_skill AS b ON b.job_id = jobs.job_id
            JOIN main.skills AS s ON s.skill_id = b.skill_id
            WHERE b.proficiency_level IS NOT NULL AND s.skill_category IS NOT NULL
        )
        SELECT name, ARRAY[{levels}]::FLOAT[] AS levels, COUNT(*) AS jobs
        FROM job_levels
        GROUP BY name
        ORDER BY name = 'Uncategorized / Others', 3 DESC, name
    """, [*params, *(level.lower() for level in PROFICIENCY_LEVELS)])

    last_month = min(date_to or last_date, last_date).replace(day=1)
    months = [_add_months(last_month, index + 1 - TREND_MONTHS) for index in range(TREND_MONTHS)]
    lines = _line_names(filters)
    by_line = {name: [[] for _ in months] for name in lines}
    by_industry, by_seniority, usable = {}, {}, []
    for row in salaries:
        salary = float(row["salary"])
        by_industry.setdefault(row["industry_category"], []).append(salary)
        if row["month"] in months:
            by_line[_line_of(row["keyword"], lines)][months.index(row["month"])].append(salary)
        if SALARY_MIN <= salary <= SALARY_MAX:
            usable.append(salary)
            by_seniority.setdefault(row["seniority_level"], []).append(salary)

    top, rest = fold_industries((name, len(values)) for name, values in by_industry.items())
    industries = sorted(
        ({"name": name, "salary": round(median(by_industry[name])), "jobs": count} for name, count in top),
        key=lambda item: -item["salary"])
    if rest:
        others = [salary for name in rest for salary in by_industry[name]]
        industries.append({
            "name": None, "values": rest, "salary": round(median(others)), "jobs": len(others)})

    return {
        "last_date": last_date.isoformat(),
        "cards": {
            "coverage": round(counts["disclosed"] * 100 / counts["jobs"], 1) if counts["jobs"] else None,
            "median_salary": round(median(float(row["salary"]) for row in salaries)) if salaries else None,
            "skills_per_job": round(counts["job_skills"] / counts["jobs"], 1) if counts["jobs"] else None,
            "top_skill": skills[0]["name"] if skills else None,
            "jobs": counts["jobs"],
            "disclosed": counts["disclosed"],
        },
        "months": [item.isoformat() for item in months],
        "trend": [
            {"name": name, "values": [round(median(values)) if values else None for values in by_month],
             "jobs": [len(values) for values in by_month]}
            for name, by_month in by_line.items()
        ],
        "buckets": salary_buckets(usable),
        "industry": industries,
        "seniority": [
            {"name": name, **box_stats(by_seniority[name])} for name in SENIORITY_ORDER if name in by_seniority
        ],
        "skills": skills,
        "proficiency": proficiency,
    }


def fetch_dashboard(tab, query):
    """The data of one tab ("overview" or "salary") for the filters in the URL."""
    options = fetch_filter_options()
    last_date = options["last_date"]
    if last_date is None:
        return None
    filters, date_from, date_to = clean_filters(query, options)
    if tab == "overview":
        last_date = shown_date(query, options)

    asked = repr((last_date, filters, date_from, date_to)).encode("utf-8")
    key = f"dashboard:{tab}:{hashlib.sha256(asked).hexdigest()}"
    data = cache.get(key)
    if data is None:
        if tab == "salary":
            data = build_salary(filters, date_from, date_to, last_date)
        else:
            data = build_overview(filters, last_date)
        cache.set(key, data, CACHE_SECONDS)
    return data
