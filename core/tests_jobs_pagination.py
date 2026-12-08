"""The jobs pager must not reveal how many pages (and so how many jobs) there are."""

from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse


TOTAL_JOBS = 30 * 4137 - 7  # 4137 pages of 30
LAST_PAGE = "4137"


def fake_job(n):
    return {"job_id": str(n), "title": f"Job {n}", "skills": [], "extra_skill_count": 0}


@patch("core.views.fetch_jobs_last_updated", return_value=None)
@patch("core.views.fetch_keywords", return_value=[])
@patch("core.views.fetch_cities", return_value=[])
@patch("core.views.fetch_seniority_levels", return_value=[])
@patch("core.views.fetch_platforms", return_value=[])
@patch("core.views.count_jobs", return_value=TOTAL_JOBS)
class JobsPaginationTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["is_guest"] = True
        session.save()

    def get_page(self, page, fetch_jobs):
        fetch_jobs.return_value = [fake_job(i) for i in range(30)]
        return self.client.get(reverse("jobs"), {"page": page})

    @patch("core.views.fetch_jobs")
    def test_pager_shows_page_number_without_total(self, fetch_jobs, *_):
        response = self.get_page(1, fetch_jobs)

        self.assertContains(response, "Page 1<")
        self.assertNotContains(response, LAST_PAGE)
        self.assertNotContains(response, "Page 1 of")
        self.assertNotIn("total_pages", response.context)

    @patch("core.views.fetch_jobs")
    def test_page_past_the_end_goes_back_to_first_page(self, fetch_jobs, *_):
        response = self.get_page(99999, fetch_jobs)

        self.assertEqual(response.context["current_page"], 1)
        self.assertEqual(fetch_jobs.call_args.kwargs["offset"], 0)
        self.assertNotContains(response, LAST_PAGE)

    @patch("core.views.fetch_jobs")
    def test_last_real_page_still_works(self, fetch_jobs, *_):
        response = self.get_page(4137, fetch_jobs)

        self.assertEqual(response.context["current_page"], 4137)
        self.assertFalse(response.context["has_next"])
        self.assertTrue(response.context["has_previous"])
