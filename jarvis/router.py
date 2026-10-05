import logging

from jarvis.client import generate_text
from jarvis.prompts import SYSTEM_INSTRUCTION, build_augmented_prompt
from jarvis.schemas import JarvisResponse
from jarvis.tools import RetrievalError, fill_form, retrieve

logger = logging.getLogger(__name__)

# Maximum question length in characters (core/views.py imports this value).
MAX_QUESTION_LENGTH = 1500

# Rough estimate, not measured: room for a formatted answer with several groups.
# If answers get cut off, raise it.
ANSWER_MAX_OUTPUT_TOKENS = 1500

# Maximum number of job postings shown under the answer. This only cuts the
# list shown to the user; the answer itself still sees all the data.
MAX_SOURCES_SHOWN = 10

# Conversation memory (follow-up questions such as "what about Hanoi?").
# Step 1 (the form) sees only the user's own earlier questions; step 3 (the answer)
# sees the last messages of both sides. Long answers are clipped harder than questions.
HISTORY_QUESTIONS_FOR_FORM = 8
HISTORY_MESSAGES_FOR_ANSWER = 10
# 8 questions can be spread over 16 messages (question, answer, question, ...).
HISTORY_MESSAGES_TO_LOAD = HISTORY_QUESTIONS_FOR_FORM * 2
HISTORY_USER_CHARS = 500
HISTORY_ASSISTANT_CHARS = 300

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

# Friendly messages shown to the user. Technical details only go to the log.
RETRIEVAL_ERROR_MESSAGES = {
    "form": {
        "vi": "Mình chưa hiểu rõ câu hỏi này. Bạn thử diễn đạt lại ngắn gọn hơn nhé.",
        "en": "I could not understand that question. Please try rephrasing it more briefly.",
    },
    "search": {
        "vi": "Hệ thống tra cứu dữ liệu đang gặp sự cố. Bạn vui lòng thử lại sau nhé.",
        "en": "The data lookup is having a problem right now. Please try again later.",
    },
}


from . import rag_log  # noqa: E402


def _normalize(value: str) -> str:
    return " ".join(value.lower().split())


def _contains_any(question: str, values: tuple[str, ...]) -> bool:
    return any(value in question for value in values)


def _retrieval_error_message(stage: str, is_vietnamese: bool) -> str:
    messages = RETRIEVAL_ERROR_MESSAGES.get(stage, RETRIEVAL_ERROR_MESSAGES["search"])
    return messages["vi" if is_vietnamese else "en"]


def _clip(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "\u2026"


def _clean_history(history) -> list:
    """Keep only well-formed user/assistant messages: whitespace collapsed, clipped.

    Input : history - list of {"role": "user"|"assistant", "content": str}, oldest first
    Output: the same shape; anything malformed or empty is dropped.
    """
    cleaned = []
    for item in history or []:
        role = item.get("role") if isinstance(item, dict) else None
        if role not in ("user", "assistant"):
            continue
        limit = HISTORY_USER_CHARS if role == "user" else HISTORY_ASSISTANT_CHARS
        content = _clip(item.get("content"), limit)
        if content:
            cleaned.append({"role": role, "content": content})
    return cleaned


def answer_question(
    question: str,
    language: str = "en",
    history: list | None = None,
) -> JarvisResponse:
    question = " ".join(question.split())
    is_vietnamese = language.lower().startswith("vi")

    if not question:
        raise ValueError("Question cannot be empty.")

    if len(question) > MAX_QUESTION_LENGTH:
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

        rag_log.set_status("blocked")
        return JarvisResponse(answer=answer)

    # Earlier turns of the same conversation (signed-in users; empty for guests).
    history = _clean_history(history)
    form_history = [m["content"] for m in history if m["role"] == "user"][
        -HISTORY_QUESTIONS_FOR_FORM:
    ]
    answer_history = history[-HISTORY_MESSAGES_FOR_ANSWER:]
    rag_log.set_history(len(form_history), len(answer_history))

    # Step 1: Gemini turns the question into a form. Step 2: run the search.
    # Questions unrelated to job data skip the search (result stays None).
    try:
        rag_log.stage_start("router")
        form = fill_form(question, form_history) if form_history else fill_form(question)
        rag_log.stage_end("router")
        rag_log.set_form(form)
        if form.needs_market_data:
            rag_log.stage_start("retrieval")
            result = retrieve(form)
            rag_log.stage_end("retrieval")
            rag_log.set_sources_found(result)
        else:
            result = None
    except RetrievalError as exc:
        logger.warning("Retrieval failed at stage %s.", exc.stage)
        rag_log.set_status("retrieval_error", error=f"stage={exc.stage}")
        return JarvisResponse(
            answer=_retrieval_error_message(exc.stage, is_vietnamese),
        )

    # Step 3: Gemini writes the answer. Errors here propagate to the view,
    # which already turns them into a generic 503 response.
    prompt = build_augmented_prompt(question, result, answer_history)

    rag_log.stage_start("answer")
    answer = generate_text(
        prompt=prompt,
        system_instruction=SYSTEM_INSTRUCTION,
        max_output_tokens=ANSWER_MAX_OUTPUT_TOKENS,
    )
    rag_log.stage_end("answer")

    # Show the job list only when the user asked to find jobs, at most
    # MAX_SOURCES_SHOWN postings.
    sources = result.sources[:MAX_SOURCES_SHOWN] if (result and form.wants_job_list) else []

    return JarvisResponse(
        answer=answer,
        sources=sources,
    )