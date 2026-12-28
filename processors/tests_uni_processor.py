"""Tests for the salary cleaning in uni_processor.py. No database needed.

    python -m unittest processors.tests_uni_processor
"""
import unittest

import pandas as pd

from processors.uni_processor import clean_salary_and_experience


def clean(platform, min_salary, max_salary, currency, unit="Month"):
    """Clean one row and return its (min_salary, max_salary, salary_currency, is_salary_disclosed), None for missing."""
    df = pd.DataFrame({
        "platform": pd.Series([platform], dtype="string"),
        "external_id": pd.Series(["1"], dtype="string"),
        "min_salary": pd.Series([min_salary], dtype="Int64"),
        "max_salary": pd.Series([max_salary], dtype="Int64"),
        "salary_currency": pd.Series([currency], dtype="string"),
        "salary_unit_text": pd.Series([unit], dtype="string"),
        "is_salary_disclosed": pd.Series([pd.NA], dtype="boolean"),
        "min_experience": pd.Series([pd.NA], dtype="Int64"),
        "max_experience": pd.Series([pd.NA], dtype="Int64"),
    })
    row = clean_salary_and_experience(df).iloc[0]
    columns = ("min_salary", "max_salary", "salary_currency", "is_salary_disclosed")
    return tuple(None if pd.isna(row[c]) else row[c] for c in columns)


class ImpossibleUsdSalaryTests(unittest.TestCase):
    def test_job_site_label_is_corrected_to_vnd(self):
        # VietnamWorks 2094010, shown on the site as "20tr-25tr"
        self.assertEqual(clean("VietnamWorks", 20_000_000, 25_000_000, "USD"), (20_000_000, 25_000_000, "VND", True))
        # VietnamWorks 2088119, "up to 30tr": the minimum is sent as 0
        self.assertEqual(clean("VietnamWorks", 0, 30_000_000, "USD"), (None, 30_000_000, "VND", True))
        self.assertEqual(clean("TopCV", 18_000_000, None, "USD"), (18_000_000, None, "VND", True))

    def test_wrong_amount_from_the_model_is_cleared(self):
        # LinkedIn 4442495910 says "Upto 1800$", Facebook 7efeb832cd says "Max 5,000 USD"
        self.assertEqual(clean("LinkedIn", 18_000_000, None, "USD"), (None, None, None, False))
        self.assertEqual(clean("Facebook", None, 5_000_000, "USD"), (None, None, None, False))

    def test_threshold(self):
        self.assertEqual(clean("VietnamWorks", None, 1_000_000, "USD")[2], "VND")
        self.assertEqual(clean("VietnamWorks", None, 999_999, "USD")[2], "USD")

    def test_real_usd_salaries_are_untouched(self):
        self.assertEqual(clean("Facebook", 1_500, 3_000, "USD"), (1_500, 3_000, "USD", True))
        self.assertEqual(clean("LinkedIn", 200_000, 400_000, "USD", "Year"), (200_000, 400_000, "USD", True))

    def test_vnd_and_missing_values_are_untouched(self):
        self.assertEqual(clean("Facebook", 20_000_000, 25_000_000, "VND"), (20_000_000, 25_000_000, "VND", True))
        self.assertEqual(clean("VietnamWorks", 20_000_000, 25_000_000, None), (20_000_000, 25_000_000, None, True))
        self.assertEqual(clean("VietnamWorks", None, None, "USD"), (None, None, None, False))


if __name__ == "__main__":
    unittest.main()
