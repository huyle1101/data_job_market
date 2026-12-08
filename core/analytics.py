"""Lightweight first-party usage statistics for the admin-only stats page.

A middleware records one SiteVisit row per successful HTML page view and per
answered Faro question. It never stores IP addresses, user agents or session
ids, sets no cookie, and a failure here can never break a request.
"""
import hashlib
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import ChatMessage, ChatSession, JobTracker, SiteVisit

logger = logging.getLogger(__name__)

# Paths that are never counted as page views.
IGNORED_PREFIXES = (
    "/static/",
    "/media/",
    "/admin/",
    "/api/",
    "/i18n/",
    "/stats/",
    "/favicon",
    "/robots.txt",
)
FARO_CHAT_PATH = "/api/jarvis/chat/"
BOT_MARKERS = ("bot", "crawler", "spider", "slurp", "curl", "wget", "python-requests", "headless")

RANGE_CHOICES = (7, 30, 90)
DEFAULT_RANGE = 30

ROUTE_LABELS = {
    "home": "Login",
    "jobs": "Find Jobs",
    "job_detail": "Job detail",
    "dashboard": "Dashboard",
    "job_tracker": "Job Tracker",
    "jarvis": "Faro",
    "about": "About",
    "privacy": "Privacy Policy",
    "terms": "Terms of Use",
    "signup": "Sign up",
}


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")


def _hash(*parts):
    raw = "|".join([settings.SECRET_KEY, *map(str, parts)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def visitor_identity(request):
    """Return (audience, visitor_key) without storing anything identifying."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return SiteVisit.Audience.USER, _hash("user", user.pk)

    session = getattr(request, "session", None)
    if session is not None and session.get("is_guest") and session.session_key:
        return SiteVisit.Audience.GUEST, _hash("session", session.session_key)

    # Anonymous: a daily-rotating hash, so the same person cannot be followed across days.
    today = timezone.localdate().isoformat()
    return SiteVisit.Audience.ANONYMOUS, _hash(
        "anon", today, _client_ip(request), request.META.get("HTTP_USER_AGENT", "")
    )


def _is_bot(request):
    agent = request.META.get("HTTP_USER_AGENT", "").lower()
    return not agent or any(marker in agent for marker in BOT_MARKERS)


def _should_record(request, response):
    path = request.path
    if response.status_code != 200 or _is_bot(request):
        return None

    if request.method == "POST" and path == FARO_CHAT_PATH:
        return SiteVisit.Kind.FARO

    if request.method != "GET" or path.startswith(IGNORED_PREFIXES):
        return None
    if "text/html" not in response.get("Content-Type", ""):
        return None
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return None
    return SiteVisit.Kind.PAGE


class SiteVisitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            kind = _should_record(request, response)
            if kind is not None:
                audience, key = visitor_identity(request)
                match = getattr(request, "resolver_match", None)
                user = request.user if audience == SiteVisit.Audience.USER else None
                SiteVisit.objects.create(
                    kind=kind,
                    audience=audience,
                    path=request.path[:255],
                    route=(match.url_name or "")[:100] if match else "",
                    visitor_key=key,
                    user=user,
                )
        except Exception:
            logger.exception("Could not record site visit.")
        return response


# ---------------------------------------------------------------------------
# Aggregation for the stats page
# ---------------------------------------------------------------------------

def _pct_change(current, previous):
    if not previous:
        return None
    return round((current - previous) * 100 / previous)


def build_stats(days):
    now = timezone.now()
    start = now - timedelta(days=days)
    prev_start = start - timedelta(days=days)
    User = get_user_model()

    pages = SiteVisit.objects.filter(kind=SiteVisit.Kind.PAGE)
    current_pages = pages.filter(created_at__gte=start)
    previous_pages = pages.filter(created_at__gte=prev_start, created_at__lt=start)

    page_views = current_pages.count()
    prev_page_views = previous_pages.count()
    visitors = current_pages.values("visitor_key").distinct().count()
    prev_visitors = previous_pages.values("visitor_key").distinct().count()

    faro = SiteVisit.objects.filter(kind=SiteVisit.Kind.FARO, created_at__gte=start)
    faro_questions = faro.count()
    prev_faro_questions = SiteVisit.objects.filter(
        kind=SiteVisit.Kind.FARO, created_at__gte=prev_start, created_at__lt=start
    ).count()

    total_users = User.objects.count()
    new_users = User.objects.filter(date_joined__gte=start).count()
    active_users = (
        current_pages.filter(audience=SiteVisit.Audience.USER)
        .values("visitor_key").distinct().count()
    )

    # Daily series (local time), with empty days filled in.
    tz = timezone.get_current_timezone()
    daily_rows = (
        current_pages.annotate(day=TruncDate("created_at", tzinfo=tz))
        .values("day")
        .annotate(views=Count("id"), visitors=Count("visitor_key", distinct=True))
    )
    by_day = {row["day"]: row for row in daily_rows}
    today = timezone.localdate()
    series = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        row = by_day.get(day, {})
        series.append({
            "day": day,
            "views": row.get("views", 0),
            "visitors": row.get("visitors", 0),
        })
    peak = max([item["views"] for item in series] + [1])
    for item in series:
        item["views_pct"] = round(item["views"] * 100 / peak, 1)
        item["visitors_pct"] = round(item["visitors"] * 100 / peak, 1)
    label_every = 1 if days <= 7 else (5 if days <= 30 else 15)
    for index, item in enumerate(series):
        item["show_label"] = (len(series) - 1 - index) % label_every == 0

    # Top pages.
    top_routes = list(
        current_pages.values("route").annotate(views=Count("id")).order_by("-views")[:8]
    )
    top_max = max([row["views"] for row in top_routes] + [1])
    for row in top_routes:
        row["label"] = ROUTE_LABELS.get(row["route"], row["route"] or "Other")
        row["pct"] = round(row["views"] * 100 / top_max, 1)

    # Audience split (by unique visitors).
    audience_counts = {
        row["audience"]: row["n"]
        for row in current_pages.values("audience").annotate(n=Count("visitor_key", distinct=True))
    }
    audience_total = sum(audience_counts.values()) or 1
    audience = [
        {
            "key": key,
            "label": label,
            "count": audience_counts.get(key, 0),
            "pct": round(audience_counts.get(key, 0) * 100 / audience_total, 1),
            "color": color,
        }
        for key, label, color in (
            (SiteVisit.Audience.USER, "Signed-in users", "#304B8E"),
            (SiteVisit.Audience.GUEST, "Guests", "#4688BD"),
            (SiteVisit.Audience.ANONYMOUS, "Not signed in", "#83D7EA"),
        )
    ]

    recent_users = list(
        User.objects.order_by("-date_joined").values("username", "date_joined", "last_login")[:8]
    )

    return {
        "days": days,
        "range_choices": RANGE_CHOICES,
        "cards": {
            "page_views": page_views,
            "page_views_change": _pct_change(page_views, prev_page_views),
            "visitors": visitors,
            "visitors_change": _pct_change(visitors, prev_visitors),
            "faro_questions": faro_questions,
            "faro_change": _pct_change(faro_questions, prev_faro_questions),
            "total_users": total_users,
            "new_users": new_users,
            "active_users": active_users,
        },
        "series": series,
        "top_routes": top_routes,
        "audience": audience,
        "recent_users": recent_users,
        "totals": {
            "saved_conversations": ChatSession.objects.count(),
            "saved_messages": ChatMessage.objects.filter(role="user").count(),
            "tracked_jobs": JobTracker.objects.count(),
            "tracked_jobs_new": JobTracker.objects.filter(created_at__gte=start).count(),
            "all_time_views": pages.count(),
        },
    }
