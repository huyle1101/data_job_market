from django.conf import settings
from django.db import models


class JobTracker(models.Model):
    class Status(models.TextChoices):
        SAVED = "saved", "Saved"
        APPLIED = "applied", "Applied"
        INTERVIEW = "interview", "Interview"
        OFFER = "offer", "Offer"
        REJECTED = "rejected", "Rejected"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="job_trackers")
    job_id = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SAVED)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "job_id"], name="unique_user_tracked_job"),
        ]
        ordering = ["-updated_at"]


# Bump when the key terms change: every account is asked again on its next login.
TERMS_VERSION = "2026-12"


class TermsAcceptance(models.Model):
    """The key-terms version a user agreed to. No row: never agreed (first login)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="terms_acceptance",
    )
    version = models.CharField(max_length=20)
    accepted_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "core_terms_acceptance"

    @classmethod
    def has_accepted(cls, user):
        return cls.objects.filter(user=user, version=TERMS_VERSION).exists()

    @classmethod
    def record(cls, user):
        cls.objects.update_or_create(user=user, defaults={"version": TERMS_VERSION})


class FaroPreference(models.Model):
    """Per-user Faro settings. A missing row means the defaults (history saved)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="faro_preference",
    )
    save_history = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "jarvis_preference"

    @classmethod
    def saves_history(cls, user):
        if not getattr(user, "is_authenticated", False):
            return False
        value = (
            cls.objects.filter(user=user)
            .values_list("save_history", flat=True)
            .first()
        )
        return True if value is None else value


class ChatSession(models.Model):
    """One Faro conversation owned by a signed-in user."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="jarvis_sessions",
    )
    title = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "jarvis_chat_session"
        ordering = ["-updated_at", "-id"]
        indexes = [
            models.Index(
                fields=["user", "-updated_at"],
                name="jarvis_sess_user_upd_idx",
            ),
        ]

    def __str__(self):
        return self.title


class ChatMessage(models.Model):
    """One question or answer inside a ChatSession."""

    ROLE_CHOICES = [
        ("user", "User"),
        ("assistant", "Assistant"),
    ]

    session = models.ForeignKey(
        ChatSession,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    sources = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "jarvis_chat_message"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(
                fields=["session", "created_at"],
                name="jarvis_msg_sess_created_idx",
            ),
        ]

    def __str__(self):
        return f"{self.role}: {self.content[:40]}"


class SiteVisit(models.Model):
    """One page view (or Faro question) recorded for the admin statistics page.

    No IP address, user agent or session id is stored. ``visitor_key`` is a
    one-way hash: the user id for signed-in users, the session for guests, and
    for anonymous visitors a hash of request details that changes every day.
    """

    class Kind(models.TextChoices):
        PAGE = "page", "Page view"
        FARO = "faro", "Faro question"

    class Audience(models.TextChoices):
        USER = "user", "Signed-in user"
        GUEST = "guest", "Guest"
        ANONYMOUS = "anonymous", "Anonymous"

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.PAGE)
    audience = models.CharField(max_length=10, choices=Audience.choices)
    path = models.CharField(max_length=255)
    route = models.CharField(max_length=100, blank=True)
    visitor_key = models.CharField(max_length=64)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="site_visits",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "core_site_visit"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["kind", "created_at"], name="site_visit_kind_created_idx"),
        ]

    def __str__(self):
        return f"{self.kind} {self.path} @ {self.created_at:%Y-%m-%d %H:%M}"
