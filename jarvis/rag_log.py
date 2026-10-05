"""Per-request JSONL log for the J.A.R.V.I.S. RAG flow.

One JSON line per question goes to rag_logs/rag_YYYY-MM-DD.jsonl, plus a short
summary line on stdout (visible with `docker logs`). The log never contains user
names, user ids, IP addresses or API keys; it only records whether the user was
logged in.

Every helper is a silent no-op when begin() was not called (for example unit
tests that call answer_question directly), and a logging failure can never
break a chat request.
"""
import contextvars
import dataclasses
import functools
import json
import os
import sys
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from django.conf import settings

RETENTION_DAYS = 30
MAX_TEXT_CHARS = 20000
STAGES = ("router", "retrieval", "answer")

# One box per request (per thread); begin() creates it, finish() empties it.
_box = contextvars.ContextVar("rag_log_box", default=None)
_last_prune = None


def clock() -> float:
    return time.perf_counter()


def _safe(func):
    """Swallow any error so logging never breaks the chat."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception:
            return None

    return wrapper


def _enabled() -> bool:
    if os.getenv("RAG_LOG_ENABLED", "1") == "0":
        return False
    return sys.argv[1:2] != ["test"]  # do not write logs while running tests


@_safe
def begin(question: str, language: str, logged_in: bool) -> None:
    _box.set({
        "t0": clock(),
        "req_id": uuid.uuid4().hex[:6],
        "lang": language,
        "logged_in": bool(logged_in),
        "question": question,
        "form": None,
        "sources_found": None,
        "history": None,
        "llm_calls": [],
        "ms": {},
        "open": {},
        "stage": None,
        "status": None,
        "error": None,
    })


@_safe
def stage_start(name: str) -> None:
    box = _box.get()
    if box is None:
        return
    box["open"][name] = clock()
    box["stage"] = name


@_safe
def stage_end(name: str) -> None:
    box = _box.get()
    if box is None:
        return
    started = box["open"].pop(name, None)
    if started is not None:
        box["ms"][name] = round((clock() - started) * 1000)
    if box["stage"] == name:
        box["stage"] = None


@_safe
def set_form(form) -> None:
    box = _box.get()
    if box is None:
        return
    if dataclasses.is_dataclass(form) and not isinstance(form, type):
        box["form"] = dataclasses.asdict(form)
    else:
        box["form"] = dict(vars(form))


@_safe
def set_sources_found(result) -> None:
    box = _box.get()
    if box is not None:
        box["sources_found"] = len(getattr(result, "sources", None) or [])


@_safe
def set_history(form_questions: int, answer_messages: int) -> None:
    """How many earlier messages the two Gemini steps were given (0 = none)."""
    box = _box.get()
    if box is not None:
        box["history"] = {
            "form_questions": int(form_questions),
            "answer_messages": int(answer_messages),
        }


@_safe
def note_llm(model: str, fallback: bool, tries: int, seconds: float) -> None:
    box = _box.get()
    if box is None:
        return
    box["llm_calls"].append({
        "stage": box["stage"],
        "model": model,
        "fallback": bool(fallback),
        "retries": max(tries - 1, 0),
        "ms": round(seconds * 1000),
    })


@_safe
def set_status(status: str, error: str | None = None) -> None:
    box = _box.get()
    if box is not None:
        box["status"] = status
        box["error"] = error


def describe(exc: BaseException) -> str:
    """Short, key-free description of an exception (and its cause)."""
    try:
        text = f"{type(exc).__name__}: {exc}"
        cause = exc.__cause__
        if cause is not None:
            text += f" (cause: {type(cause).__name__}: {cause})"
        return text[:300]
    except Exception:
        return "unknown error"


@_safe
def finish(status: str | None = None, answer: str | None = None,
           sources_shown: int | None = None, error: str | None = None) -> None:
    box = _box.get()
    if box is None:
        return
    _box.set(None)

    ms = {name: box["ms"][name] for name in STAGES if name in box["ms"]}
    ms["total"] = round((clock() - box["t0"]) * 1000)

    tools = []
    if "retrieval" in box["ms"]:
        tools.append({
            "name": "retrieve",
            "sources": box["sources_found"],
            "ms": box["ms"]["retrieval"],
        })

    answer = answer or ""
    record = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "req_id": box["req_id"],
        "lang": box["lang"],
        "logged_in": box["logged_in"],
        "question": box["question"][:MAX_TEXT_CHARS],
        "form": box["form"],
        "tools": tools,
        "history": box.get("history"),
        "llm_calls": box["llm_calls"],
        "sources_shown": sources_shown or 0,
        "ms": ms,
        "answer": answer[:MAX_TEXT_CHARS],
        "answer_chars": len(answer),
        "status": box["status"] or status or "ok",
        "error": box["error"] or error,
        "failed_stage": box["stage"],  # stage still open when the request ended
    }

    if not _enabled():
        return
    try:
        _write(json.dumps(record, ensure_ascii=False, default=str))
    except Exception:
        pass
    try:
        print(
            f"[rag] {record['req_id']} status={record['status']} lang={record['lang']} "
            f"logged_in={record['logged_in']} total_ms={ms['total']}",
            flush=True,
        )
    except Exception:
        pass


def _write(line: str) -> None:
    global _last_prune
    log_dir = Path(settings.BASE_DIR) / "rag_logs"
    log_dir.mkdir(exist_ok=True)
    path = log_dir / f"rag_{date.today().isoformat()}.jsonl"
    # One append-mode write per line, so concurrent workers do not interleave.
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o644)
    try:
        os.write(fd, (line + "\n").encode("utf-8"))
    finally:
        os.close(fd)

    today = date.today()
    if _last_prune != today:  # prune old files at most once a day per process
        _last_prune = today
        _prune(log_dir, today)


def _prune(log_dir: Path, today: date) -> None:
    cutoff = today - timedelta(days=RETENTION_DAYS)
    for path in log_dir.glob("rag_*.jsonl"):
        try:
            if date.fromisoformat(path.stem[4:]) < cutoff:
                path.unlink()
        except (ValueError, OSError):
            continue
