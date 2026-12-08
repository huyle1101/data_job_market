from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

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
