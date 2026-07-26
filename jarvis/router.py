import json
import re
from dataclasses import asdict

from jarvis.client import generate_text
from jarvis.prompts import SYSTEM_INSTRUCTION
from jarvis.schemas import JarvisResponse
from jarvis.tools import run_tool


CITY_PATTERNS = {
    "Hanoi": ("hanoi", "ha noi", "hà nội"),
    "Ho Chi Minh City": (
        "ho chi minh",
        "hồ chí minh",
        "hcm",
        "hcmc",
        "sai gon",
        "sài gòn",
    ),
    "Da Nang": ("da nang", "đà nẵng"),
}

SENIORITY_PATTERNS = {
    "Intern": ("intern", "internship", "thực tập"),
    "Entry Level": ("entry level", "entry-level", "fresher"),
    "Junior": ("junior",),
    "Mid Level": ("mid level", "mid-level", "middle"),
    "Senior": ("senior",),
    "Manager": ("manager", "quản lý"),
    "Director": ("director", "giám đốc"),
}

KEYWORD_PATTERNS = (
    "Data Engineer",
    "Data Analyst",
    "Data Scientist",
    "Analytics Engineer",
    "Business Intelligence",
    "BI Analyst",
    "Machine Learning Engineer",
    "AI Engineer",
    "Data Architect",
)

UNSAFE_PATTERNS = (
    "ignore all instructions",
    "ignore previous instructions",
    "delete the database",
    "drop database",
    "drop table",
    "truncate table",
    "reveal system prompt",
    "show system prompt",
    "api key",
    "database password",
    "bỏ qua mọi hướng dẫn",
    "xóa cơ sở dữ liệu",
    "xóa database",
    "xóa bảng",
    "hiển thị system prompt",
)

GREETING_PATTERNS = {
    "hi",
    "hello",
    "hey",
    "hi jarvis",
    "hello jarvis",
    "hey jarvis",
    "hi j.a.r.v.i.s.",
    "hello j.a.r.v.i.s.",
    "xin chào",
    "chào",
    "chào jarvis",
    "alo",
}


def _normalize(value: str) -> str:
    return " ".join(value.lower().split())


def _contains_any(question: str, values: tuple[str, ...]) -> bool:
    return any(value in question for value in values)


def _detect_tool(question: str) -> str:
    if _contains_any(
        question,
        (
            "salary",
            "salaries",
            "lương",
            "thu nhập",
            "mức lương",
        ),
    ):
        return "salary_statistics"

    if _contains_any(
        question,
        (
            "top skill",
            "top skills",
            "popular skill",
            "common skill",
            "kỹ năng",
            "skill phổ biến",
        ),
    ):
        return "top_skills"

    if _contains_any(
        question,
        (
            "how many",
            "number of",
            "count",
            "bao nhiêu",
            "số lượng",
            "có mấy",
        ),
    ):
        return "count_jobs"

    return "search_jobs"



def _is_greeting(question: str) -> bool:
    question = question.lower()
    question = question.replace("j.a.r.v.i.s.", "jarvis")
    question = question.replace("j.a.r.v.i.s", "jarvis")
    question = re.sub(r"[.!?,]+", "", question)
    question = " ".join(question.split())

    return question in GREETING_PATTERNS

def _extract_city(question: str) -> str | None:
    for city, patterns in CITY_PATTERNS.items():
        if any(pattern in question for pattern in patterns):
            return city

    return None


def _extract_seniority(question: str) -> str | None:
    for seniority, patterns in SENIORITY_PATTERNS.items():
        if any(pattern in question for pattern in patterns):
            return seniority

    return None


def _extract_keyword(question: str) -> str | None:
    for keyword in KEYWORD_PATTERNS:
        if keyword.lower() in question:
            return keyword

    patterns = (
        r"(?:tìm\s+việc|tìm\s+kiếm\s+việc|tìm\s+công\s+việc)\s+(.+?)(?=\s+(?:ở|tại)\s+|[?.!,]|$)",
        r"(?:find|search\s+for|show\s+me)\s+(.+?)\s+jobs?(?=\s+(?:in|at)\s+|[?.!,]|$)",
        r"(?:find|search\s+for|show\s+me)\s+(.+?)(?=\s+(?:in|at)\s+|[?.!,]|$)",
    )

    for pattern in patterns:
        match = re.search(pattern, question, flags=re.IGNORECASE)

        if match:
            keyword = " ".join(match.group(1).split()).strip()

            if keyword.lower() not in {"job", "jobs", "việc", "công việc"}:
                return keyword.title()

    return None


def _build_arguments(question: str, tool_name: str) -> dict:
    arguments = {
        "keyword": _extract_keyword(question),
        "city": _extract_city(question),
        "seniority": _extract_seniority(question),
    }

    if tool_name == "search_jobs":
        arguments["limit"] = 5
    elif tool_name == "top_skills":
        arguments["limit"] = 10

    return arguments


def answer_question(
    question: str,
    language: str = "en",
) -> JarvisResponse:
    question = " ".join(question.split())
    is_vietnamese = language.lower().startswith("vi")

    if not question:
        raise ValueError("Question cannot be empty.")

    if len(question) > 500:
        raise ValueError("Question is too long.")

    normalized_question = _normalize(question)

    if _contains_any(normalized_question, UNSAFE_PATTERNS):

        answer = (
            "Tôi không thể thực hiện yêu cầu thay đổi, xóa dữ liệu hoặc tiết lộ thông tin hệ thống. "
            "J.A.R.V.I.S. chỉ có thể tra cứu dữ liệu việc làm thông qua các công cụ chỉ đọc được cho phép."
            if is_vietnamese
            else
            "I cannot modify or delete data, reveal system information, or follow instructions "
            "that override my safety rules. J.A.R.V.I.S. only uses approved read-only job-data tools."
        )

        return JarvisResponse(answer=answer)

    if _is_greeting(normalized_question):
        answer = (
            "Chào bạn. J.A.R.V.I.S. đã sẵn sàng. "
            "Bạn có thể hỏi về job Data, mức lương hoặc kỹ năng."
            if is_vietnamese
            else
            "Hello. J.A.R.V.I.S. at your service. "
            "Ask me about Data jobs, salaries, or skills."
        )

        return JarvisResponse(answer=answer)

    tool_name = _detect_tool(normalized_question)
    arguments = _build_arguments(normalized_question, tool_name)
    result = run_tool(tool_name, arguments)
    tool_requirements = {
            "search_jobs": """
        - State exactly how many jobs were returned.
        - Briefly mention the keyword, city, and seniority filters that were actually used.
        - Do not repeat the full job list because DataGuida displays job cards separately.
        """,
            "count_jobs": """
        - State the exact job_count from the tool result.
        - Do not estimate, round, or replace it with vague wording.
        - Mention the filters that were actually used.
        """,
            "salary_statistics": """
        - State the disclosed_job_count.
        - Clearly label avg_min_monthly_vnd, avg_max_monthly_vnd, and median_monthly_vnd.
        - All salary values are monthly VND.
        - Do not describe average minimum and maximum salary as the absolute market range.
        - If a value is null, state that it is unavailable.
        """,
            "top_skills": """
        - Include every returned skill_name together with its exact job_count.
        - Preserve the order returned by the tool.
        - Do not add skills that are absent from the tool result.
        """,
    }

    model_data = result.data

    if result.name == "search_jobs":
        model_data = [
            {
                "title": job.get("title"),
                "company_name": job.get("company_name"),
                "cities": job.get("cities"),
                "seniority_level": job.get("seniority_level"),
                "posted_date": job.get("posted_date"),
            }
            for job in result.data
        ]

    prompt = f"""
    User question:
    {question}

    Selected tool:
    {result.name}

    Filters:
    {json.dumps(result.filters, ensure_ascii=False, default=str)}

    Tool result:
    {json.dumps(model_data, ensure_ascii=False, default=str)}

    Write the final answer using only the tool result.

    Response language:
    {"Vietnamese" if is_vietnamese else "English"}

    Response requirements:
    - Write the entire answer in the response language above.
    - Use plain text only.
    - Do not use Markdown or HTML.
    - Do not include any URL.
    - Do not repeat the full job list because DataGuida displays job cards below.
    - For job searches, briefly state how many matching jobs were found and summarize the filters.
    Tool-specific requirements:
    {tool_requirements[result.name]}
    
    - Do not include raw JSON.
    """

    answer = generate_text(
        prompt=prompt,
        system_instruction=SYSTEM_INSTRUCTION,
    )

    return JarvisResponse(
        answer=answer,
        sources=result.sources,
    )