from django.contrib.auth import authenticate, login, logout
from django.views.decorators.http import require_GET, require_POST
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.urls import reverse
from django.utils.formats import date_format
from django.utils.translation import get_language, gettext as _
from django.views.decorators.cache import never_cache
from .dashboard_queries import fetch_dashboard, fetch_filter_options, value_labels
from .queries import (
    count_jobs,
    fetch_cities,
    fetch_job_detail,
    fetch_jobs,
    fetch_jobs_by_ids,
    fetch_jobs_last_updated,
    fetch_keywords,
    fetch_next_jobs,
    fetch_platforms,
    fetch_seniority_levels,
)
from django.http import Http404, JsonResponse
from django.db import transaction
from .models import ChatMessage, ChatSession, FaroPreference, JobTracker, RecoveryCode, TermsAcceptance
from django.contrib.auth import get_user_model
import time
from django.utils.http import url_has_allowed_host_and_scheme
from django.shortcuts import get_object_or_404, redirect, render
import json
import logging
logger = logging.getLogger(__name__)
from jarvis import rag_log
from jarvis.router import MAX_QUESTION_LENGTH, answer_question

EXPERIENCE_OPTIONS = [
    ("no_experience", "No experience"),
    ("under_1_year", "Under 1 year"),
    ("1_2_years", "1–2 years"),
    ("2_3_years", "2–3 years"),
    ("3_5_years", "3–5 years"),
    ("5_plus_years", "5+ years"),
]

SALARY_OPTIONS = [
    ("under_10m", "Under ₫10M/month"),
    ("10_20m", "₫10M–20M/month"),
    ("20_30m", "₫20M–30M/month"),
    ("30_50m", "₫30M–50M/month"),
    ("50m_plus", "₫50M+/month"),
]


def home(request):
    if request.user.is_authenticated:
        return redirect("jobs")

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        user = authenticate(request, username=username, password=password)

        if user is not None:
            if TermsAcceptance.has_accepted(user):
                login(request, user)
                return _after_login(user)

            # First login (or the key terms changed): the password was right,
            # but the session only signs in once the person agrees to the terms.
            request.session[PENDING_TERMS_KEY] = {
                "user_id": user.pk,
                "backend": user.backend,
                "expires": time.time() + PENDING_TERMS_SECONDS,
            }
            return render(request, "core/home.html", {"terms_pending": True})

        return render(
            request,
            "core/home.html",
            {"login_error": "Invalid username or password."},
        )

    return render(request, "core/home.html")


PENDING_TERMS_KEY = "pending_terms_login"
PENDING_TERMS_SECONDS = 10 * 60


@require_POST
def accept_terms(request):
    """Finish a first login after the person agreed to the key terms."""
    pending = request.session.pop(PENDING_TERMS_KEY, None)
    if not isinstance(pending, dict) or pending.get("expires", 0) < time.time():
        return redirect("home")

    user = get_user_model().objects.filter(pk=pending.get("user_id"), is_active=True).first()
    if user is None:
        return redirect("home")

    TermsAcceptance.record(user)
    login(request, user, backend=pending.get("backend"))
    return _after_login(user)


@require_POST
def decline_terms(request):
    request.session.pop(PENDING_TERMS_KEY, None)
    return redirect("home")


def about(request):
    return render(request, "core/about.html")


def privacy_policy(request):
    return render(request, "core/privacy.html")


def terms_of_use(request):
    return render(request, "core/terms.html")


def signup(request):
    if request.user.is_authenticated:
        return redirect("jobs")

    form = UserCreationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        user = form.save()
        # The sign-up form can only be sent after agreeing to the key terms.
        TermsAcceptance.record(user)
        login(request, user)
        return _show_recovery_code(request, user, RecoveryCode.issue(user), reason="signup")

    return render(request, "core/signup.html", {"form": form})


# ---------------------------------------------------------------------------
# Recovery codes: DataGuida collects no email, so a forgotten password is reset
# with the account's recovery code (see RecoveryCode).
# ---------------------------------------------------------------------------
FRESH_RECOVERY_CODE_KEY = "fresh_recovery_code"


def _after_login(user):
    """Accounts without a recovery code are offered one once per login."""
    if RecoveryCode.objects.filter(user=user).exists():
        return redirect("jobs")
    return redirect(reverse("recovery_code") + "?prompt=1")


def _show_recovery_code(request, user, code, reason):
    """Keep a just-issued code in the session for exactly one page view (post/redirect/get)."""
    request.session[FRESH_RECOVERY_CODE_KEY] = {
        "code": code,
        "username": user.get_username(),
        "reason": reason,  # signup, new or reset
    }
    return redirect("recovery_code")


@never_cache
def recovery_code(request):
    """Show a just-issued code once; otherwise the signed-in user's code status."""
    fresh = request.session.pop(FRESH_RECOVERY_CODE_KEY, None)
    if isinstance(fresh, dict) and fresh.get("code"):
        reason = fresh.get("reason")
        return render(request, "core/recovery_code.html", {
            "code": fresh["code"],
            "code_username": fresh.get("username", ""),
            "reason": reason,
            "next_url": reverse("home") if reason == "reset" else reverse("jobs"),
        })

    if not request.user.is_authenticated:
        return redirect("home")
    return render(request, "core/recovery_code.html", {
        "record": RecoveryCode.objects.filter(user=request.user).first(),
        "prompt": request.GET.get("prompt") == "1",
    })


@require_POST
@login_required(login_url="/")
def recovery_code_create(request):
    """Create (or replace) the signed-in user's recovery code."""
    code = RecoveryCode.issue(request.user)
    return _show_recovery_code(request, request.user, code, reason="new")


@never_cache
def forgot_password(request):
    """Reset a password with username + recovery code. No email is ever involved."""
    if request.user.is_authenticated:
        return redirect("jobs")

    context = {"username": ""}
    if request.method == "POST":
        User = get_user_model()
        username = request.POST.get("username", "").strip()
        code = request.POST.get("recovery_code", "")
        context["username"] = username
        user = User._default_manager.filter(
            **{User.USERNAME_FIELD: username}, is_active=True
        ).first()

        if not RecoveryCode.verify(user, code):
            # One message for every failure: it never says whether the username exists.
            context["reset_error"] = _(
                "The username or recovery code is not correct. "
                "After 5 wrong tries, recovery is paused for 15 minutes."
            )
        else:
            form = SetPasswordForm(user, request.POST)
            if form.is_valid():
                form.save()  # also signs the account out of its other sessions
                new_code = RecoveryCode.issue(user)  # the used code stops working
                return _show_recovery_code(request, user, new_code, reason="reset")
            context["password_errors"] = [
                error for field in ("new_password1", "new_password2")
                for error in form.errors.get(field, [])
            ]

    return render(request, "core/forgot_password.html", context)

@require_POST
def guest_access(request):
    request.session["is_guest"] = True
    request.session.set_expiry(0)
    return redirect("jobs")

@require_POST
def exit_guest(request):
    request.session.pop("is_guest", None)
    return redirect("home")

# @login_required(login_url="/")
def jobs(request):
    is_guest = (
        not request.user.is_authenticated
        and request.session.get("is_guest", False)
    )

    if not request.user.is_authenticated and not is_guest:
        return redirect("home")

    platforms = fetch_platforms()
    seniority_levels = fetch_seniority_levels()
    cities = fetch_cities()
    keywords = fetch_keywords()
    jobs_last_updated = fetch_jobs_last_updated()

    selected_platform = request.GET.get("platform", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip().lower()
    selected_keyword = request.GET.get("keyword", "").strip()
    selected_seniority = request.GET.get("seniority", "").strip()
    selected_experience = request.GET.get("experience", "").strip()
    selected_salary = request.GET.get("salary", "").strip()
    selected_location = request.GET.get("location", "").strip()

    if selected_platform not in platforms:
        selected_platform = ""

    if selected_sort not in {"newest", "oldest", "past_7_days", "past_month"}:
        selected_sort = "newest"

    if selected_seniority not in seniority_levels:
        selected_seniority = ""

    if selected_experience not in dict(EXPERIENCE_OPTIONS):
        selected_experience = ""

    if selected_salary not in dict(SALARY_OPTIONS):
        selected_salary = ""

    if selected_location not in cities:
        selected_location = ""

    filter_args = {
        "platform": selected_platform or None,
        "sort": selected_sort,
        "keyword": selected_keyword or None,
        "seniority": selected_seniority or None,
        "experience": selected_experience or None,
        "salary": selected_salary or None,
        "location": selected_location or None,
    }

    per_page = 30
    total_jobs = count_jobs(**filter_args)
    total_pages = max((total_jobs + per_page - 1) // per_page, 1)

    try:
        current_page = int(request.GET.get("page", 1))
    except (TypeError, ValueError):
        current_page = 1

    # The number of pages is never shown: with 30 jobs per page it would give
    # away the total number of jobs. A page past the end goes back to page 1
    # rather than to the last page, whose number would reveal the same thing.
    if current_page < 1 or current_page > total_pages:
        current_page = 1
    offset = (current_page - 1) * per_page

    jobs_data = fetch_jobs(
        limit=per_page,
        offset=offset,
        **filter_args,
    )
    
    tracked_job_ids = set()

    if request.user.is_authenticated:
        tracked_job_ids = set(
            JobTracker.objects.filter(
                user=request.user,
                job_id__in=[job["job_id"] for job in jobs_data],
            ).values_list("job_id", flat=True)
        )

    for job in jobs_data:
        job["is_tracked"] = str(job["job_id"]) in tracked_job_ids

    query_params = request.GET.copy()
    query_params.pop("page", None)

    return render(
        request,
        "core/jobs.html",
        {
            "is_guest": is_guest,
            "jobs": jobs_data,
            "keywords": keywords,
            "platforms": platforms,
            "seniority_levels": seniority_levels,
            "cities": cities,
            "experience_options": EXPERIENCE_OPTIONS,
            "salary_options": SALARY_OPTIONS,
            "selected_platform": selected_platform,
            "selected_sort": selected_sort,
            "selected_keyword": selected_keyword,
            "selected_seniority": selected_seniority,
            "selected_experience": selected_experience,
            "selected_salary": selected_salary,
            "selected_location": selected_location,
            "total_jobs": total_jobs,
            "current_page": current_page,
            "has_previous": current_page > 1,
            "has_next": current_page < total_pages,
            "previous_page": current_page - 1,
            "next_page": current_page + 1,
            "query_string": query_params.urlencode(),
            "jobs_last_updated": jobs_last_updated,
            "tracked_count": (
                JobTracker.objects.filter(user=request.user).count()
                if request.user.is_authenticated
                else None
            ),
        },
    )

@require_GET
def site_stats(request):
    """Usage statistics. Only superusers can see this page; everyone else gets a 404."""
    if not (request.user.is_authenticated and request.user.is_superuser):
        raise Http404("Page not found.")

    from .analytics import DEFAULT_RANGE, RANGE_CHOICES, build_stats

    try:
        days = int(request.GET.get("days", DEFAULT_RANGE))
    except (TypeError, ValueError):
        days = DEFAULT_RANGE
    if days not in RANGE_CHOICES:
        days = DEFAULT_RANGE

    return render(request, "core/stats.html", build_stats(days))


def dashboard(request):
    options = fetch_filter_options()
    labels = value_labels()
    titles = {
        "keyword": _("Job position"),
        "city": _("City"),
        "seniority": _("Seniority level"),
        "industry": _("Industry"),
        "work_type": _("Work type"),
        "education": _("Education level"),
    }
    vietnamese = get_language() == "vi"
    month_format = "m/Y" if vietnamese else "M Y"
    thousands = "." if vietnamese else ","
    return render(request, "core/dashboard.html", {
        "months": [
            (f"{month:%Y-%m}", date_format(month, month_format), jobs, f"{jobs:,}".replace(",", thousands))
            for month, jobs in options["months"]
        ],
        "filters": [
            {
                "name": name,
                "title": title,
                "options": [(value, labels.get(value, value)) for value in options["filters"][name]],
            }
            for name, title in titles.items()
        ],
        "labels": labels,
        "proficiency_levels": [
            _("Basic"), _("Intermediate"), _("Advanced"), _("Expert"), _("Nice to have"), _("Not mentioned"),
        ],
    })


@require_GET
def dashboard_data(request):
    tab = "salary" if request.GET.get("tab") == "salary" else "overview"
    data = fetch_dashboard(tab, request.GET)
    if data is None:
        return JsonResponse({"error": "no data"}, status=503)
    return JsonResponse(data)


@login_required(login_url="/")
def job_tracker(request):
    trackers = list(JobTracker.objects.filter(user=request.user))
    jobs = fetch_jobs_by_ids([tracker.job_id for tracker in trackers])
    jobs_by_id = {str(job["job_id"]): job for job in jobs}

    tracked_jobs = [
        {
            "tracker": tracker,
            "job": jobs_by_id.get(str(tracker.job_id)),
        }
        for tracker in trackers
    ]

    return render(
        request,
        "core/job_tracker.html",
        {"tracked_jobs": tracked_jobs},
    )


@require_POST
@login_required(login_url="/")
def update_job_tracker(request, job_id):
    tracker = get_object_or_404(JobTracker, user=request.user, job_id=job_id)
    updated_fields = []

    if "status" in request.POST:
        status = request.POST.get("status", "").strip()

        if status not in JobTracker.Status.values:
            return JsonResponse({"ok": False, "error": "Invalid status."}, status=400)

        tracker.status = status
        updated_fields.append("status")

    if "note" in request.POST:
        tracker.note = request.POST.get("note", "").strip()
        updated_fields.append("note")

    if not updated_fields:
        return JsonResponse({"ok": False, "error": "No data provided."}, status=400)

    tracker.save(update_fields=[*updated_fields, "updated_at"])

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({
            "ok": True,
            "status": tracker.status,
            "note": tracker.note,
            "updated_at": tracker.updated_at.isoformat(),
        })

    return redirect("job_tracker")


def job_detail(request, job_id):
    is_guest = (
        not request.user.is_authenticated
        and request.session.get("is_guest", False)
    )

    if not request.user.is_authenticated and not is_guest:
        return redirect("home")

    job = fetch_job_detail(job_id)

    if job is None:
        raise Http404("Job not found.")

    next_jobs = fetch_next_jobs(job_id, limit=4)
    is_tracked = (
    request.user.is_authenticated
    and JobTracker.objects.filter(user=request.user, job_id=job_id).exists()
)

    return render(
        request,
        "core/job_detail.html",
        {
            "is_guest": is_guest,
            "job": job,
            "next_jobs": next_jobs,
            "is_tracked": is_tracked,
        },
    )
   
   
@require_POST
def toggle_job_tracker(request, job_id):
    if not request.user.is_authenticated:
        return redirect("home")

    if fetch_job_detail(job_id) is None:
        raise Http404("Job not found.")

    tracker = JobTracker.objects.filter(user=request.user, job_id=job_id).first()

    if tracker:
        tracker.delete()
    else:
        JobTracker.objects.create(user=request.user, job_id=job_id)

    next_url = request.POST.get("next")

    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)

    return redirect("job_detail", job_id=job_id)

    
@require_POST
def logout_view(request):
    logout(request)
    return redirect("home")

def jarvis(request):
    is_guest = (
        not request.user.is_authenticated
        and request.session.get("is_guest", False)
    )

    if not request.user.is_authenticated and not is_guest:
        return redirect("home")

    return render(
        request,
        "core/jarvis.html",
        {"is_guest": is_guest},
    )


@require_POST
def jarvis_chat(request):
    is_guest = (
        not request.user.is_authenticated
        and request.session.get("is_guest", False)
    )

    if not request.user.is_authenticated and not is_guest:
        return JsonResponse(
            {"ok": False, "error": "Authentication required."},
            status=403,
        )

    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse(
            {"ok": False, "error": "Invalid JSON request."},
            status=400,
        )

    question = payload.get("question")

    if not isinstance(question, str):
        return JsonResponse(
            {"ok": False, "error": "Question must be a string."},
            status=400,
        )

    question = " ".join(question.split())

    if not question:
        return JsonResponse(
            {"ok": False, "error": "Please enter a question."},
            status=400,
        )

    if len(question) > MAX_QUESTION_LENGTH:
        return JsonResponse(
            {"ok": False, "error": "The question is too long."},
            status=400,
        )

    # Signed-in users can switch history saving off. Then nothing is stored
    # (no conversation, no question log) and the browser sends the recent
    # turns itself so follow-up questions still have context.
    save_history = FaroPreference.saves_history(request.user)

    chat_session = None
    session_id = payload.get("session_id")
    if save_history and session_id is not None:
        if isinstance(session_id, bool) or not isinstance(session_id, int):
            return JsonResponse(
                {"ok": False, "error": "Invalid conversation."},
                status=400,
            )
        chat_session = ChatSession.objects.filter(
            pk=session_id, user=request.user
        ).first()
        if chat_session is None:
            return JsonResponse(
                {"ok": False, "error": "Conversation not found."},
                status=404,
            )

    if request.user.is_authenticated and not save_history:
        history = _clean_client_history(payload.get("history"))
    else:
        history = _load_chat_history(chat_session)

    if save_history or not request.user.is_authenticated:
        rag_log.begin(question, request.LANGUAGE_CODE, request.user.is_authenticated)
    try:
        result = answer_question(
            question,
            language=request.LANGUAGE_CODE,
            history=history,
        ).to_dict()
    except ValueError as exc:
        rag_log.finish("rejected", error=rag_log.describe(exc))
        return JsonResponse(
            {"ok": False, "error": str(exc)},
            status=400,
        )
    except Exception as exc:
        logger.exception("Faro request failed.")
        rag_log.finish("error", error=rag_log.describe(exc))
        return JsonResponse(
            {
                "ok": False,
                "error": "Faro could not process that request.",
            },
            status=503,
        )

    rag_log.finish(
        answer=result.get("answer"),
        sources_shown=len(result.get("sources") or []),
    )

    response_data = {"ok": True, **result}
    if request.user.is_authenticated:
        response_data["history_saved"] = save_history
    if save_history:
        # Only reached when answer_question returned normally, so requests that
        # raised (503) are never stored. Guests are never stored.
        try:
            response_data["session_id"] = _save_chat_turn(
                request.user, chat_session, question, result
            )
        except Exception:
            logger.exception("Could not save Faro conversation history.")

    return JsonResponse(response_data)


# ---------------------------------------------------------------------------
# Faro conversation history (signed-in users only)
# ---------------------------------------------------------------------------
SESSION_TITLE_LENGTH = 60
SESSION_LIST_LIMIT = 200  # display cap for the sidebar only; nothing is deleted


def _history_auth_error():
    return JsonResponse(
        {"ok": False, "error": "Authentication required."},
        status=403,
    )


def _history_not_found():
    return JsonResponse(
        {"ok": False, "error": "Conversation not found."},
        status=404,
    )


def _load_chat_history(chat_session):
    """The last messages of an open conversation, oldest first, for follow-up questions.

    Called BEFORE the current turn is saved, so it never contains the current question.
    Returns [] for a new conversation, for guests, or if the database read fails
    (the question is then answered on its own, as before).
    """
    if chat_session is None:
        return []
    from jarvis.router import HISTORY_MESSAGES_TO_LOAD

    try:
        rows = list(
            ChatMessage.objects.filter(session=chat_session)
            .order_by("-created_at", "-id")
            .values("role", "content")[:HISTORY_MESSAGES_TO_LOAD]
        )
    except Exception:
        logger.exception("Could not load Faro conversation history.")
        return []
    rows.reverse()
    return rows


CLIENT_HISTORY_MESSAGE_CHARS = 4000


def _clean_client_history(raw):
    """Recent turns sent by the browser when history saving is off.

    Only {"role": "user"|"assistant", "content": str} items are kept, capped
    to the same number of messages the server would load itself.
    """
    if not isinstance(raw, list):
        return []
    from jarvis.router import HISTORY_MESSAGES_TO_LOAD

    cleaned = []
    for item in raw[-HISTORY_MESSAGES_TO_LOAD:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        content = content.strip()[:CLIENT_HISTORY_MESSAGE_CHARS]
        if content:
            cleaned.append({"role": role, "content": content})
    return cleaned


@require_POST
def jarvis_preferences(request):
    """Turn Faro history saving on or off for the signed-in user."""
    if not request.user.is_authenticated:
        return _history_auth_error()

    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        payload = None

    value = payload.get("save_history") if isinstance(payload, dict) else None
    if not isinstance(value, bool):
        return JsonResponse(
            {"ok": False, "error": "save_history must be true or false."},
            status=400,
        )

    FaroPreference.objects.update_or_create(
        user=request.user, defaults={"save_history": value}
    )
    return JsonResponse({"ok": True, "save_history": value})


def _save_chat_turn(user, chat_session, question, result):
    """Store one question/answer pair, creating the session on first use."""
    with transaction.atomic():
        if chat_session is None:
            title = question
            if len(title) > SESSION_TITLE_LENGTH:
                title = title[: SESSION_TITLE_LENGTH - 1].rstrip() + "\u2026"
            chat_session = ChatSession.objects.create(user=user, title=title)

        ChatMessage.objects.create(
            session=chat_session,
            role="user",
            content=question,
        )
        ChatMessage.objects.create(
            session=chat_session,
            role="assistant",
            content=result.get("answer") or "",
            sources=result.get("sources") or [],
        )
        chat_session.save(update_fields=["updated_at"])

    return chat_session.id


@require_GET
def jarvis_sessions(request):
    if not request.user.is_authenticated:
        return _history_auth_error()

    sessions = ChatSession.objects.filter(user=request.user)[:SESSION_LIST_LIMIT]
    return JsonResponse({
        "ok": True,
        "sessions": [
            {
                "id": item.id,
                "title": item.title,
                "updated_at": item.updated_at.isoformat(),
            }
            for item in sessions
        ],
    })


@require_GET
def jarvis_session_detail(request, session_id):
    if not request.user.is_authenticated:
        return _history_auth_error()

    chat_session = ChatSession.objects.filter(
        pk=session_id, user=request.user
    ).first()
    if chat_session is None:
        return _history_not_found()

    return JsonResponse({
        "ok": True,
        "session": {"id": chat_session.id, "title": chat_session.title},
        "messages": [
            {
                "role": item.role,
                "content": item.content,
                "sources": item.sources,
            }
            for item in chat_session.messages.all()
        ],
    })


@require_POST
def jarvis_session_delete(request, session_id):
    if not request.user.is_authenticated:
        return _history_auth_error()

    deleted, _ = ChatSession.objects.filter(
        pk=session_id, user=request.user
    ).delete()
    if not deleted:
        return _history_not_found()

    return JsonResponse({"ok": True})
