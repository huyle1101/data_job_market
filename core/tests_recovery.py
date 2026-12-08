"""Password recovery without email: recovery codes."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import RecoveryCode, TermsAcceptance

PASSWORD = "old-pass-12345-long"
NEW_PASSWORD = "new-pass-67890-long"


def _make_user(username="member"):
    user = get_user_model().objects.create_user(username, password=PASSWORD)
    TermsAcceptance.record(user)
    return user


def _reset(client, username, code, password=NEW_PASSWORD, confirm=None):
    return client.post(reverse("forgot_password"), {
        "username": username,
        "recovery_code": code,
        "new_password1": password,
        "new_password2": confirm or password,
    })


class RecoveryCodeModelTests(TestCase):
    def setUp(self):
        self.user = _make_user()

    def test_code_is_formatted_and_only_a_hash_is_stored(self):
        code = RecoveryCode.issue(self.user)
        self.assertRegex(code, r"^[A-Z2-9]{4}(-[A-Z2-9]{4}){3}$")
        stored = RecoveryCode.objects.get(user=self.user).code_hash
        self.assertNotIn(RecoveryCode.normalize(code), stored)
        self.assertTrue(stored.startswith("pbkdf2_") or "$" in stored)

    def test_verify_accepts_any_case_spaces_and_dashes(self):
        code = RecoveryCode.issue(self.user)
        sloppy = " " + code.lower().replace("-", " ") + " "
        self.assertTrue(RecoveryCode.verify(self.user, sloppy))

    def test_issue_replaces_the_old_code(self):
        old = RecoveryCode.issue(self.user)
        new = RecoveryCode.issue(self.user)
        self.assertFalse(RecoveryCode.verify(self.user, old))
        self.assertTrue(RecoveryCode.verify(self.user, new))

    def test_locks_after_five_wrong_codes_even_for_the_right_one(self):
        code = RecoveryCode.issue(self.user)
        for _ in range(RecoveryCode.MAX_ATTEMPTS):
            self.assertFalse(RecoveryCode.verify(self.user, "AAAA-AAAA-AAAA-AAAA"))
        self.assertIsNotNone(RecoveryCode.objects.get(user=self.user).locked_until)
        self.assertFalse(RecoveryCode.verify(self.user, code))

    def test_unknown_user_is_simply_false(self):
        self.assertFalse(RecoveryCode.verify(None, "AAAA-AAAA-AAAA-AAAA"))


class ForgotPasswordTests(TestCase):
    def setUp(self):
        self.user = _make_user()
        self.code = RecoveryCode.issue(self.user)

    def test_login_page_links_to_forgot_password(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, reverse("forgot_password"))

    def test_page_asks_for_no_email(self):
        response = self.client.get(reverse("forgot_password"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'type="email"')
        self.assertNotContains(response, 'name="email"')

    def test_reset_changes_password_and_shows_a_new_code_once(self):
        response = _reset(self.client, "member", self.code)
        self.assertRedirects(response, reverse("recovery_code"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

        page = self.client.get(reverse("recovery_code"))
        new_code = page.context["code"]
        self.assertNotEqual(new_code, self.code)
        self.assertEqual(page.context["next_url"], reverse("home"))
        self.assertFalse(RecoveryCode.verify(self.user, self.code))  # used code is gone
        self.assertTrue(RecoveryCode.verify(self.user, new_code))
        # Shown once only: the next visit (not signed in) goes back to login.
        self.assertRedirects(self.client.get(reverse("recovery_code")), reverse("home"))

    def test_same_error_for_wrong_code_and_unknown_user(self):
        wrong = _reset(self.client, "member", "AAAA-AAAA-AAAA-AAAA")
        unknown = _reset(self.client, "nobody", self.code)
        self.assertEqual(wrong.context["reset_error"], unknown.context["reset_error"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_weak_new_password_keeps_the_code(self):
        response = _reset(self.client, "member", self.code, password="123", confirm="123")
        self.assertTrue(response.context["password_errors"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))
        self.assertTrue(RecoveryCode.verify(self.user, self.code))

    def test_reset_signs_out_other_sessions(self):
        other = self.client_class()
        other.post(reverse("home"), {"username": "member", "password": PASSWORD})
        self.assertEqual(other.get(reverse("recovery_code")).status_code, 200)
        _reset(self.client, "member", self.code)
        self.assertRedirects(other.get(reverse("recovery_code")), reverse("home"))


class RecoveryCodeFlowTests(TestCase):
    def test_signup_shows_the_new_accounts_code_once(self):
        response = self.client.post(reverse("signup"), {
            "username": "newbie", "password1": NEW_PASSWORD, "password2": NEW_PASSWORD,
        })
        self.assertRedirects(response, reverse("recovery_code"), fetch_redirect_response=False)
        page = self.client.get(reverse("recovery_code"))
        user = get_user_model().objects.get(username="newbie")
        self.assertTrue(RecoveryCode.verify(user, page.context["code"]))
        self.assertContains(page, page.context["code"])
        self.assertEqual(page["Cache-Control"].count("no-store"), 1)
        # Afterwards the page shows the status, not the code.
        again = self.client.get(reverse("recovery_code"))
        self.assertNotContains(again, page.context["code"])
        self.assertIsNotNone(again.context["record"])

    def test_login_without_a_code_offers_one(self):
        _make_user()
        response = self.client.post(reverse("home"), {"username": "member", "password": PASSWORD})
        self.assertRedirects(response, reverse("recovery_code") + "?prompt=1", fetch_redirect_response=False)

    def test_login_with_a_code_goes_to_jobs(self):
        RecoveryCode.issue(_make_user())
        response = self.client.post(reverse("home"), {"username": "member", "password": PASSWORD})
        self.assertRedirects(response, reverse("jobs"), fetch_redirect_response=False)

    def test_create_requires_login_and_post(self):
        url = reverse("recovery_code_create")
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(RecoveryCode.objects.exists())
        user = _make_user()
        self.client.force_login(user)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url)
        self.assertTrue(RecoveryCode.objects.filter(user=user).exists())

    def test_anonymous_status_page_goes_to_login(self):
        self.assertRedirects(self.client.get(reverse("recovery_code")), reverse("home"))
