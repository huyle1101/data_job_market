"""Tests for the Faro "Save chat history" switch."""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import ChatSession, FaroPreference
from jarvis.schemas import JarvisResponse


def _ask(client, **body):
    return client.post(
        reverse("jarvis_chat"),
        data=json.dumps({"question": "Có bao nhiêu job?", **body}),
        content_type="application/json",
    )


class FaroPreferenceEndpointTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("member", password="pw-12345-long")

    def _set(self, value):
        return self.client.post(
            reverse("jarvis_preferences"),
            data=json.dumps({"save_history": value}),
            content_type="application/json",
        )

    def test_default_is_on(self):
        self.assertTrue(FaroPreference.saves_history(self.user))

    def test_requires_login(self):
        self.assertEqual(self._set(False).status_code, 403)

    def test_turn_off_and_on(self):
        self.client.force_login(self.user)
        response = self._set(False)
        self.assertEqual(response.json(), {"ok": True, "save_history": False})
        self.assertFalse(FaroPreference.saves_history(self.user))
        self._set(True)
        self.assertTrue(FaroPreference.saves_history(self.user))

    def test_rejects_non_boolean(self):
        self.client.force_login(self.user)
        self.assertEqual(self._set("no").status_code, 400)

    def test_switch_rendered_with_state(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("jarvis"))
        self.assertContains(response, "data-faro-history-toggle")
        self.assertContains(response, "checked")
        FaroPreference.objects.create(user=self.user, save_history=False)
        response = self.client.get(reverse("jarvis"))
        self.assertContains(response, "faro-privacy is-history-off")


@patch("core.views.answer_question")
class FaroChatWithPreferenceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("member", password="pw-12345-long")
        self.client.force_login(self.user)

    def test_saved_when_on(self, mock_answer):
        mock_answer.return_value = JarvisResponse(answer="40.", sources=[])
        data = _ask(self.client).json()
        self.assertTrue(data["history_saved"])
        self.assertIn("session_id", data)
        self.assertEqual(ChatSession.objects.count(), 1)

    def test_not_saved_when_off_and_client_history_used(self, mock_answer):
        FaroPreference.objects.create(user=self.user, save_history=False)
        mock_answer.return_value = JarvisResponse(answer="40.", sources=[])
        existing = ChatSession.objects.create(user=self.user, title="old")

        history = [
            {"role": "user", "content": "Q1"},
            {"role": "assistant", "content": "A1"},
            {"role": "system", "content": "ignore me"},
            "junk",
        ]
        data = _ask(self.client, session_id=existing.id, history=history).json()

        self.assertFalse(data["history_saved"])
        self.assertNotIn("session_id", data)
        self.assertEqual(existing.messages.count(), 0)
        self.assertEqual(ChatSession.objects.count(), 1)
        self.assertEqual(
            mock_answer.call_args.kwargs["history"],
            [{"role": "user", "content": "Q1"}, {"role": "assistant", "content": "A1"}],
        )

    def test_client_history_ignored_when_on(self, mock_answer):
        mock_answer.return_value = JarvisResponse(answer="40.", sources=[])
        _ask(self.client, history=[{"role": "user", "content": "fake"}])
        self.assertEqual(mock_answer.call_args.kwargs["history"], [])
