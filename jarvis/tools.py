from typing import Any, Callable

from core.queries import (
    count_jobs_for_jarvis,
    get_salary_statistics_for_jarvis,
    get_top_skills_for_jarvis,
    search_jobs_for_jarvis,
)
from jarvis.schemas import ToolResult


SENIORITY_MAP = {
    "intern": "Intern",
    "entry level": "Entry Level",
    "entry-level": "Entry Level",
    "junior": "Junior",
    "mid level": "Mid Level",
    "mid-level": "Mid Level",
    "senior": "Senior",
    "manager": "Manager",
    "director": "Director",
}


def _clean_text(value: Any, field_name: str, max_length: int = 100) -> str | None:
    if value is None:
        return None

    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")

    value = " ".join(value.split())

    if not value:
        return None

    if len(value) > max_length:
        raise ValueError(f"{field_name} is too long.")

    return value


def _clean_seniority(value: Any) -> str | None:
    value = _clean_text(value, "seniority", 30)

    if value is None:
        return None

    seniority = SENIORITY_MAP.get(value.lower())

    if seniority is None:
        raise ValueError("Unsupported seniority level.")

    return seniority


def _clean_limit(value: Any, default: int, maximum: int) -> int:
    if value is None:
        return default

    try:
        value = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer.") from exc

    if value < 1:
        raise ValueError("limit must be greater than zero.")

    return min(value, maximum)


def search_jobs_tool(arguments: dict[str, Any]) -> ToolResult:
    keyword = _clean_text(arguments.get("keyword"), "keyword")
    city = _clean_text(arguments.get("city"), "city")
    seniority = _clean_seniority(arguments.get("seniority"))
    limit = _clean_limit(arguments.get("limit"), default=5, maximum=10)

    filters = {
        "keyword": keyword,
        "city": city,
        "seniority": seniority,
        "limit": limit,
    }
    jobs = search_jobs_for_jarvis(**filters)

    sources = [
        {
            "job_id": job["job_id"],
            "title": job["title"],
            "company_name": job["company_name"],
            "cities": job["cities"],
            "url": job["detail_url"],
        }
        for job in jobs
    ]

    return ToolResult("search_jobs", filters, jobs, sources)


def count_jobs_tool(arguments: dict[str, Any]) -> ToolResult:
    filters = {
        "keyword": _clean_text(arguments.get("keyword"), "keyword"),
        "city": _clean_text(arguments.get("city"), "city"),
        "seniority": _clean_seniority(arguments.get("seniority")),
    }

    return ToolResult(
        "count_jobs",
        filters,
        {"job_count": count_jobs_for_jarvis(**filters)},
    )


def salary_statistics_tool(arguments: dict[str, Any]) -> ToolResult:
    filters = {
        "keyword": _clean_text(arguments.get("keyword"), "keyword"),
        "city": _clean_text(arguments.get("city"), "city"),
        "seniority": _clean_seniority(arguments.get("seniority")),
    }

    return ToolResult(
        "salary_statistics",
        filters,
        get_salary_statistics_for_jarvis(**filters),
    )


def top_skills_tool(arguments: dict[str, Any]) -> ToolResult:
    filters = {
        "keyword": _clean_text(arguments.get("keyword"), "keyword"),
        "city": _clean_text(arguments.get("city"), "city"),
        "seniority": _clean_seniority(arguments.get("seniority")),
        "limit": _clean_limit(arguments.get("limit"), default=10, maximum=10),
    }

    return ToolResult(
        "top_skills",
        filters,
        get_top_skills_for_jarvis(**filters),
    )


TOOL_REGISTRY: dict[str, Callable[[dict[str, Any]], ToolResult]] = {
    "search_jobs": search_jobs_tool,
    "count_jobs": count_jobs_tool,
    "salary_statistics": salary_statistics_tool,
    "top_skills": top_skills_tool,
}


def run_tool(name: str, arguments: dict[str, Any] | None = None) -> ToolResult:
    tool = TOOL_REGISTRY.get(name)

    if tool is None:
        raise ValueError("Unsupported tool.")

    return tool(arguments or {})