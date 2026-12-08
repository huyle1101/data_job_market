from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import SiteVisit

BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"


class StatsAccessTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser("boss", password="pw-12345-long")
        self.staff = User.objects.create_user("staff", password="pw-12345-long", is_staff=True)
        self.user = User.objects.create_user("member", password="pw-12345-long")
        self.url = reverse("site_stats")

    def test_anonymous_gets_404(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_guest_gets_404(self):
        self.client.post(reverse("guest_access"))
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_regular_and_staff_users_get_404(self):
        for user in (self.user, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_superuser_sees_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url, {"days": 7})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["days"], 7)

    def test_invalid_range_falls_back(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url, {"days": "abc"})
        self.assertEqual(response.context["days"], 30)

    def test_nav_link_only_for_superuser(self):
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse("about")), self.url)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("about")), self.url)


class SiteVisitMiddlewareTests(TestCase):
    def test_records_html_page_view_without_ip(self):
        self.client.get(reverse("about"), HTTP_USER_AGENT=BROWSER, REMOTE_ADDR="203.0.113.9")
        visit = SiteVisit.objects.get()
        self.assertEqual(visit.kind, SiteVisit.Kind.PAGE)
        self.assertEqual(visit.route, "about")
        self.assertEqual(visit.audience, SiteVisit.Audience.ANONYMOUS)
        self.assertNotIn("203.0.113.9", visit.visitor_key)

    def test_signed_in_visit_is_linked_to_user(self):
        user = get_user_model().objects.create_user("member", password="pw-12345-long")
        self.client.force_login(user)
        self.client.get(reverse("about"), HTTP_USER_AGENT=BROWSER)
        visit = SiteVisit.objects.get()
        self.assertEqual(visit.audience, SiteVisit.Audience.USER)
        self.assertEqual(visit.user, user)

    def test_skips_bots_static_and_errors(self):
        self.client.get(reverse("about"), HTTP_USER_AGENT="Googlebot/2.1")
        self.client.get(reverse("about"))  # no user agent
        self.client.get("/does-not-exist/", HTTP_USER_AGENT=BROWSER)
        self.client.get(reverse("site_stats"), HTTP_USER_AGENT=BROWSER)
        self.assertEqual(SiteVisit.objects.count(), 0)


class FaroPrivacyNoticeTests(TestCase):
    def test_signed_in_notice_links_to_stored_history(self):
        user = get_user_model().objects.create_user("member", password="pw-12345-long")
        self.client.force_login(user)
        response = self.client.get(reverse("jarvis"))
        self.assertContains(response, "faro-privacy")
        self.assertContains(response, "data-open-history")

    def test_guest_notice_has_no_history_link(self):
        self.client.post(reverse("guest_access"))
        response = self.client.get(reverse("jarvis"))
        self.assertContains(response, "faro-privacy")
        self.assertNotContains(response, "data-open-history")


class TermsModalTests(TestCase):
    def test_login_and_signup_show_terms_modal(self):
        for name in ("home", "signup"):
            response = self.client.get(reverse(name))
            self.assertContains(response, 'id="termsModal"')
            self.assertContains(response, "data-requires-terms")


class FirstLoginTermsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("member", password="pw-12345-long")

    def _login(self):
        return self.client.post(reverse("home"), {"username": "member", "password": "pw-12345-long"})

    def test_first_login_asks_for_terms_before_signing_in(self):
        response = self._login()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "terms-modal-note")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_accepting_finishes_login_and_is_remembered(self):
        from core.models import RecoveryCode, TermsAcceptance
        RecoveryCode.issue(self.user)  # with a code, login goes straight to jobs
        self._login()
        response = self.client.post(reverse("accept_terms"))
        self.assertRedirects(response, reverse("jobs"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)
        self.assertTrue(TermsAcceptance.has_accepted(self.user))

        self.client.logout()
        response = self._login()
        self.assertRedirects(response, reverse("jobs"), fetch_redirect_response=False)

    def test_decline_keeps_signed_out(self):
        self._login()
        self.client.post(reverse("decline_terms"))
        response = self.client.post(reverse("accept_terms"))
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_accept_without_pending_login_does_nothing(self):
        response = self.client.post(reverse("accept_terms"))
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_wrong_password_never_reaches_terms(self):
        response = self.client.post(reverse("home"), {"username": "member", "password": "nope"})
        self.assertNotContains(response, "terms-modal-note")

    def test_signup_records_acceptance(self):
        from core.models import TermsAcceptance
        self.client.post(reverse("signup"), {
            "username": "newbie", "password1": "Very-long-pass-123", "password2": "Very-long-pass-123",
        })
        user = get_user_model().objects.get(username="newbie")
        self.assertTrue(TermsAcceptance.has_accepted(user))

    def test_terms_button_on_app_pages(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("about"))
        self.assertContains(response, "app-terms-button")
        self.assertContains(response, 'data-mode="view"')


class PruneSiteVisitsTests(TestCase):
    def _visit(self, days_ago):
        visit = SiteVisit.objects.create(
            kind=SiteVisit.Kind.PAGE, audience=SiteVisit.Audience.ANONYMOUS,
            path="/", visitor_key="k",
        )
        # auto_now_add ignores a value passed to create(), so set the date afterwards.
        SiteVisit.objects.filter(pk=visit.pk).update(created_at=timezone.now() - timedelta(days=days_ago))

    def test_deletes_only_visits_older_than_the_limit(self):
        self._visit(10)
        self._visit(29)
        self._visit(31)
        self._visit(400)
        call_command("prune_site_visits", stdout=StringIO())
        self.assertEqual(SiteVisit.objects.count(), 2)

    def test_dry_run_deletes_nothing(self):
        self._visit(400)
        out = StringIO()
        call_command("prune_site_visits", "--dry-run", stdout=out)
        self.assertEqual(SiteVisit.objects.count(), 1)
        self.assertIn("1 visits", out.getvalue())

    def test_days_option_overrides_the_default(self):
        self._visit(31)
        self._visit(400)
        call_command("prune_site_visits", "--days", "90", stdout=StringIO())
        self.assertEqual(SiteVisit.objects.count(), 1)

    def test_refuses_zero_days(self):
        with self.assertRaises(CommandError):
            call_command("prune_site_visits", "--days", "0", stdout=StringIO())
