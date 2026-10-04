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


class ChatSession(models.Model):
    """One J.A.R.V.I.S. conversation owned by a signed-in user."""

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
