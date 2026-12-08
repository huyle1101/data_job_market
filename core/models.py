import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import models, transaction
from django.utils import timezone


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


class RecoveryCode(models.Model):
    """The one secret that resets a forgotten password. DataGuida collects no email,
    so this code (kept by the user) is the only self-service way back into an account.

    Only a one-way hash is stored, like a password. Wrong guesses are counted per
    account: after MAX_ATTEMPTS the code is refused for LOCK_MINUTES.
    """

    # No 0/O, 1/I/L: easy to read back from paper or a screenshot.
    ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    GROUPS = 4
    GROUP_SIZE = 4  # 16 characters from 31: about 79 bits, far beyond guessing.
    MAX_ATTEMPTS = 5
    LOCK_MINUTES = 15

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="recovery_code",
    )
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField()
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "core_recovery_code"

    @classmethod
    def normalize(cls, code):
        """Accept lower case, spaces and dashes: 'abcd efgh-…' -> 'ABCDEFGH…'."""
        return "".join(ch for ch in str(code or "").upper() if ch.isalnum())

    @classmethod
    def format(cls, code):
        size = cls.GROUP_SIZE
        return "-".join(code[i:i + size] for i in range(0, len(code), size))

    @classmethod
    def issue(cls, user):
        """Create or replace the user's code. Returns the plain code: show it once, never store it."""
        code = "".join(secrets.choice(cls.ALPHABET) for _ in range(cls.GROUPS * cls.GROUP_SIZE))
        cls.objects.update_or_create(
            user=user,
            defaults={
                "code_hash": make_password(code),
                "created_at": timezone.now(),
                "failed_attempts": 0,
                "locked_until": None,
            },
        )
        return cls.format(code)

    @classmethod
    def verify(cls, user, code):
        """True if `code` is the user's current code and the account is not locked.
        A wrong code counts towards the lock. The caller replaces the code after use.
        `user` may be None (unknown username): the answer is False after the same work,
        so neither the reply nor its timing tells whether a username exists."""
        with transaction.atomic():
            record = None
            if user is not None:
                record = cls.objects.select_for_update().filter(user=user).first()
            now = timezone.now()
            if record is None or (record.locked_until and record.locked_until > now):
                make_password(cls.normalize(code))
                return False
            if check_password(cls.normalize(code), record.code_hash):
                return True
            record.failed_attempts += 1
            if record.failed_attempts >= cls.MAX_ATTEMPTS:
                record.failed_attempts = 0
                record.locked_until = now + timedelta(minutes=cls.LOCK_MINUTES)
            record.save(update_fields=["failed_attempts", "locked_until"])
            return False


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
