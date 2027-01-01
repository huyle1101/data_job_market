"""Tests of the dashboard numbers. None of them needs the database."""
from datetime import date
from unittest.mock import patch

from django.core.cache import cache
from django.http import QueryDict
from django.test import SimpleTestCase
from django.urls import reverse

from core import dashboard_queries as dq

OPTIONS = {
    "filters": {
        "keyword": ["Data Engineering", "Data Analytics", "MLOps", "Others"],
        "city": ["Hanoi", "Da Nang"],
        "work_type": ["On-site"],
        "seniority": ["Junior", "Senior"],
        "industry": ["Finance & Banking"],
        "education": ["Bachelor's Degree"],
    },
    "months": [(date(2026, 12, 1), 50), (date(2026, 11, 1), 1040), (date(2026, 9, 1), 3)],
    "last_date": date(2026, 12, 20),
}


class FilterTests(SimpleTestCase):
    def test_only_known_values_are_kept(self):
        query = QueryDict("city=Hanoi&city=Atlantis&seniority=Senior'%20OR%201=1--&keyword=MLOps")
        filters, _, _ = dq.clean_filters(query, OPTIONS)
        self.assertEqual(filters["city"], ["Hanoi"])
        self.assertEqual(filters["seniority"], [])
        self.assertEqual(filters["keyword"], ["MLOps"])

    def test_dates(self):
        _, start, end = dq.clean_filters(QueryDict("from=2026-10-01&to=soon"), OPTIONS)
        self.assertEqual((start, end), (date(2026, 10, 1), None))

    def test_month(self):
        cases = {
            "": date(2026, 12, 20),
            "month=2026-12": date(2026, 12, 20),
            "month=2026-11": date(2026, 11, 30),
            "month=2026-10": date(2026, 12, 20),  # no jobs in that month
            "month=2026-13": date(2026, 12, 20),
            "month=x": date(2026, 12, 20),
        }
        for address, day in cases.items():
            with self.subTest(address):
                self.assertEqual(dq.shown_date(QueryDict(address), OPTIONS), day)

    def test_values_go_to_sql_as_parameters(self):
        sql, params = dq._jobs_cte({"city": ["Hanoi"], "keyword": ["MLOps"]}, date(2026, 10, 1))
        self.assertNotIn("Hanoi", sql)
        self.assertNotIn("MLOps", sql)
        self.assertEqual(params, [["MLOps"], ["Hanoi"], date(2026, 10, 1)])
        self.assertEqual(sql.count("%s"), len(params))


class NumberTests(SimpleTestCase):
    def test_add_months_over_a_new_year(self):
        self.assertEqual(dq._add_months(date(2027, 1, 1), -1), date(2026, 12, 1))
        self.assertEqual(dq._add_months(date(2026, 12, 1), 1), date(2027, 1, 1))

    def test_change(self):
        self.assertEqual(dq._change(585, 373), 56.8)
        self.assertIsNone(dq._change(5, 0))
        self.assertIsNone(dq._change(None, 5))

    def test_small_industries_are_added_up(self):
        counts = [(name, 10 - index) for index, name in enumerate("abcdefgh")]
        top, rest = dq.fold_industries(counts)
        self.assertEqual([name for name, _ in top], list("abcdef"))
        self.assertEqual(rest, ["g", "h"])

    def test_a_single_small_industry_keeps_its_name(self):
        top, rest = dq.fold_industries([(name, 1) for name in "abcdefg"])
        self.assertEqual(len(top), 7)
        self.assertEqual(rest, [])

    def test_box(self):
        box = dq.box_stats([10, 20, 30, 40, 50, 500])
        self.assertEqual(box["box"], [10, 22, 35, 48, 50])
        self.assertEqual(box["outliers"], [500])
        self.assertEqual(box["jobs"], 6)
        self.assertEqual(dq.box_stats([7])["box"], [7] * 5)
        self.assertIsNone(dq.box_stats([]))

    def test_buckets(self):
        buckets = dq.salary_buckets([9_999_999, 10_000_000, 79_000_000, 80_000_000])
        self.assertEqual([bucket["jobs"] for bucket in buckets], [1, 1, 0, 0, 0, 1, 1])
        self.assertEqual(buckets[0]["pct"], 25.0)

    def test_lines_keep_the_small_keywords_apart_only_when_asked_for(self):
        lines = dq._line_names({"keyword": []})
        self.assertEqual(dq._line_of("MLOps", lines), dq.OTHERS)
        lines = dq._line_names({"keyword": ["MLOps"]})
        self.assertEqual(dq._line_of("MLOps", lines), "MLOps")


class OverviewMonthTests(SimpleTestCase):
    """A month that is still running is compared with the same days of the month before."""

    def compared_days(self, last_date):
        totals = dict.fromkeys(
            ["jobs", "jobs_before", "min_salary", "min_before", "max_salary", "max_before", "min_exp", "max_exp"])
        totals.update(jobs=3, jobs_before=2)
        with patch.object(dq, "_rows", side_effect=[[totals], [], [], []]) as rows:
            data = dq.build_overview({}, last_date)
        month, previous, days = rows.call_args_list[0].args[1][:3]
        return data, month, previous, days

    def test_running_month(self):
        data, month, previous, days = self.compared_days(date(2027, 1, 2))
        self.assertEqual((month, previous, days), (date(2027, 1, 1), date(2026, 12, 1), 2))
        self.assertFalse(data["month_is_over"])
        self.assertEqual(data["months"][0], "2026-08-01")

    def test_full_month(self):
        data, _, _, days = self.compared_days(date(2026, 11, 30))
        self.assertEqual(days, 31)
        self.assertTrue(data["month_is_over"])


class DashboardViewTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_data(self):
        with patch.object(dq, "fetch_filter_options", return_value=OPTIONS), \
                patch.object(dq, "build_salary", return_value={"cards": {}}) as build:
            for _ in range(2):
                response = self.client.get(reverse("dashboard_data"), {"tab": "salary", "city": "Hanoi"})
        self.assertEqual(response.json(), {"cards": {}})
        build.assert_called_once()  # the second answer comes from the cache

    def test_no_jobs_yet(self):
        with patch.object(dq, "fetch_filter_options", return_value={**OPTIONS, "months": [], "last_date": None}):
            self.assertEqual(self.client.get(reverse("dashboard_data")).status_code, 503)

    def test_post_is_refused(self):
        self.assertEqual(self.client.post(reverse("dashboard_data")).status_code, 405)

    def test_page(self):
        with patch("core.views.fetch_filter_options", return_value=OPTIONS):
            response = self.client.get(reverse("dashboard"), headers={"accept-language": "vi"})
        self.assertContains(response, "Bachelor&#x27;s Degree")
        self.assertContains(response, "echarts-6.1.0.min.js")
        self.assertContains(response, 'value="2026-11" data-label="11/2026"')
        self.assertContains(response, "<small>1.040 tin</small>")
        self.assertNotContains(response, "<iframe")
