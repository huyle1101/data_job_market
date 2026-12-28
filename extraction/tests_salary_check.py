"""Tests for extraction/salary_check.py. No model, GPU or database needed.

    python -m unittest extraction.tests_salary_check
"""
import io
import json
import logging
import unittest
from unittest.mock import patch

import pandas as pd

from extraction import salary_check as sc

log = logging.getLogger("tests_salary_check")
log.addHandler(logging.NullHandler())
log.propagate = False


def salary(low, high, currency="VND", unit="Month"):
    return {"min_salary": low, "max_salary": high, "salary_currency": currency, "salary_unit_text": unit}


class FakePool:
    """Answers with the given dicts (or raw strings), in order."""
    max_model_len, max_output_tokens = 1000, 100

    def __init__(self, *answers):
        self.answers = [a if isinstance(a, str) else json.dumps(a) for a in answers]
        self.prompts = []

    def count_chat_input_tokens(self, prompt):
        return 10

    def generate_batch(self, prompts, json_schemas=None):
        self.prompts = prompts
        return self.answers


class QuotedAmountsTests(unittest.TestCase):
    def test_ways_to_write_a_salary(self):
        for quote, amounts in {
            "$ 20tr-25tr /tháng": {20_000_000, 25_000_000},
            "Thu Nhập 15-20tr": {15_000_000, 20_000_000},
            "12,5 triệu": {12_500_000},
            "15tr5": {15_500_000},
            "UPTO $2K8": {2_800},
            "2k-3.5k$": {2_000, 3_500},
            "Max 5,000 USD Gross": {5_000},
            "1.800$": {1_800},
            "20.000.000 - 25.000.000 VND": {20_000_000, 25_000_000},
            "up to 60m": {60_000_000},
        }.items():
            with self.subTest(quote):
                self.assertLessEqual(amounts, sc.quoted_amounts(quote))

    def test_a_number_is_not_scaled_without_a_unit(self):
        self.assertNotIn(18_000_000, sc.quoted_amounts("Upto 1800$"))
        self.assertNotIn(5_000_000, sc.quoted_amounts("Max 5,000 USD / month"))
        self.assertNotIn(20_000_000, sc.quoted_amounts("$ 18tr-25tr /tháng"))

    def test_currency(self):
        self.assertEqual(sc.quoted_currency("$ 20tr-25tr /tháng"), "VND")
        self.assertEqual(sc.quoted_currency("Upto 1800$"), "USD")
        self.assertIsNone(sc.quoted_currency("up to 60m"))


class PayPeriodTests(unittest.TestCase):
    def test_only_a_stated_period_replaces_the_stored_one(self):
        month, year = salary(20_000_000, 40_000_000), salary(20_000_000, 40_000_000, unit="Year")
        self.assertEqual(sc.pay_period(month, year, "20 million to 40 million VND based on experience"), "Month")
        self.assertEqual(sc.pay_period(month, year, "20-40 triệu/năm"), "Year")
        self.assertEqual(sc.pay_period(salary(1, 2, unit=None), salary(1, 2, unit=None), None), "Month")


class ReviewTests(unittest.TestCase):
    def accepted(self, old, new, quote, text=None):
        return sc.review(old, new, quote, quote if text is None else text)[0]

    def test_real_errors_are_corrected(self):
        self.assertTrue(self.accepted(salary(20_000_000, 25_000_000, "USD"), salary(20_000_000, 25_000_000), "$ 20tr-25tr /tháng"))
        self.assertTrue(self.accepted(salary(18_000_000, None, "USD"), salary(None, 1_800, "USD"), "Upto 1800$"))
        self.assertTrue(self.accepted(salary(12_000, 40_000, "USD"), salary(1_200, 4_000, "USD"), "$1200 - 4000$ gross"))

    def test_wrong_readings_are_refused(self):
        impossible = salary(None, 5_000_000, "USD")
        self.assertFalse(self.accepted(impossible, salary(None, 5_000_000), "Max 5,000 USD"))  # other currency
        self.assertFalse(self.accepted(impossible, salary(None, 5_000_000), "5tr", text="no salary here"))  # invented quote
        self.assertFalse(self.accepted(impossible, salary(None, 6_000_000), "5tr"))  # amount not in the quote
        self.assertFalse(self.accepted(impossible, salary(None, None, None, None), None))
        self.assertFalse(self.accepted(impossible, salary(9_000_000, 5_000_000), "5tr 9tr"))
        self.assertFalse(self.accepted(impossible, salary(None, 5_000_000, None), "5tr"))

    def test_small_differences_keep_the_stored_salary(self):
        self.assertFalse(self.accepted(salary(15_000_000, 18_000_000), salary(None, 25_000_000), "Upto 25 Triệu"))

    def test_high_but_real_salary_stays(self):
        yearly = salary(200_000, 400_000, "USD", "Year")
        self.assertFalse(self.accepted(yearly, dict(yearly), "$200,000 - $400,000"))


@patch.object(sc, "build_prompt", side_effect=lambda text: text)
class CheckSalariesTests(unittest.TestCase):
    def frame(self, **columns):
        rows = {"external_id": ["a", "b"], "title": ["Data Analyst", "Data Engineer"],
                "pretty_salary": ["$ 20tr-25tr /tháng", None], "job_description": ["x", "Upto 1800$"],
                "min_salary": [20_000_000, 18_000_000], "max_salary": [25_000_000.0, None],
                "salary_currency": ["USD", "USD"], "salary_unit_text": ["MONTH", "Month"]}
        return pd.DataFrame({**rows, **columns})

    answers = ({"quote": "$ 20tr-25tr /tháng", **salary(20_000_000, 25_000_000)},
               {"quote": "Upto 1800$", **salary(None, 1_800, "USD")})

    def test_rows_are_corrected_and_can_be_saved(self, _):
        as_text = self.frame(min_salary=["20000000", "18000000"], max_salary=["25000000", None])  # how the model's own values are stored
        for df in (self.frame(), as_text):
            self.assertEqual(sc.check_salaries(FakePool(*self.answers), df, [0, 1], log)["corrected"], 2)
            buffer = io.BytesIO()
            df.to_parquet(buffer)
            saved = pd.read_parquet(buffer)
            self.assertEqual(sc.read_salary(saved.loc[0]), salary(20_000_000, 25_000_000))
            self.assertEqual(sc.read_salary(saved.loc[1]), salary(None, 1_800, "USD"))

    def test_the_model_does_not_see_the_stored_salary(self, _):
        pool = FakePool(*self.answers)
        sc.check_salaries(pool, self.frame(), [0, 1], log)
        self.assertNotIn("18000000", pool.prompts[1])

    def test_rows_without_a_usable_salary_are_not_sent(self, _):
        pool = FakePool()
        df = self.frame(min_salary=[None, 5_000], max_salary=[0, None], salary_currency=[None, "JPY"])
        self.assertEqual(sc.check_salaries(pool, df, [0, 1], log)["checked"], 0)
        self.assertEqual(pool.prompts, [])

    def test_bad_answers_and_errors_keep_the_salary(self, _):
        before = self.frame()
        df = self.frame()
        self.assertEqual(sc.check_salaries(FakePool("", "not json"), df, [0, 1], log)["no_answer"], 2)
        pd.testing.assert_frame_equal(df, before)
        broken = FakePool()
        broken.generate_batch = lambda *a, **k: 1 / 0
        sc.check_salaries(broken, df, [0, 1], log)
        pd.testing.assert_frame_equal(df, before)


if __name__ == "__main__":
    unittest.main()
