"""Second look at salaries that already have a value.

Most job sites send the salary in their own fields, so the extraction never asked the
model about it, and a mistake of the site went straight to the database (VietnamWorks
labels some VND salaries as USD). Here the model reads the salary from the posting, and it
replaces the stored one if that looks wrong. Salaries the model itself read during the
extraction (Facebook, LinkedIn) are checked too: "Upto 1800$" was once stored as 18,000,000 USD.

The model is not shown the stored salary: when it was, it often repeated the wrong number.
It is small and can be wrong itself, so its reading is only used if review() accepts it.
Otherwise the salary stays as it was. Every correction is logged with the old value and the
words of the posting it is based on.

Prompt: shared/salary_check_prompt.md (not in git, like the other prompts).
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Optional

import pandas as pd
from json_repair import repair_json

from shared import transform_utils as tu
from shared.config import SALARY_CURRENCIES, SALARY_UNITS

SALARY_FIELDS = ["min_salary", "max_salary", "salary_currency", "salary_unit_text"]
# where a posting can mention its salary; a platform has only some of these columns
TEXT_COLS = ["title", "pretty_salary", "salary_range", "benefits", "job_description", "comments"]

# Same rates as core/queries.py. Only used to compare sizes, never to store a value.
CURRENCY_RATES = {"VND": 1, "USD": 26294}
UNIT_RATES = {"Hour": 160, "Day": 22, "Week": 4.33, "Month": 1, "Year": 1 / 12}
# Monthly VND. Outside this range a salary is suspicious (not always wrong: some remote
# jobs pay more), and a correction must land inside it.
PLAUSIBLE_MONTHLY_VND = (2_000_000, 300_000_000)
# Closer than this to a plausible stored salary is a detail (a bonus, "up to"), not an error:
# the site's own value stays.
MIN_ERROR_FACTOR = 3

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "quote": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "min_salary": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "max_salary": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "salary_currency": {"anyOf": [{"type": "string", "enum": SALARY_CURRENCIES}, {"type": "null"}]},
        "salary_unit_text": {"anyOf": [{"type": "string", "enum": SALARY_UNITS}, {"type": "null"}]},
    },
    "required": ["quote", *SALARY_FIELDS],
    "additionalProperties": False,
}


def _amount(value) -> Optional[int]:
    """A positive whole number, or None (0 means "not given", as in uni_processor.py)."""
    number = pd.to_numeric(value, errors="coerce") if tu.has_value(value) else None
    return int(round(number)) if number is not None and pd.notna(number) and number > 0 else None


def read_salary(row) -> dict:
    """The salary fields of a row or of a model answer, in one form."""
    currency = str(row.get("salary_currency") or "").strip().upper()
    unit = str(row.get("salary_unit_text") or "").strip().title()
    return {
        "min_salary": _amount(row.get("min_salary")),
        "max_salary": _amount(row.get("max_salary")),
        "salary_currency": currency if currency in SALARY_CURRENCIES else None,
        "salary_unit_text": unit if unit in SALARY_UNITS else None,
    }


def _amounts(salary: dict) -> list[int]:
    return [a for a in (salary["min_salary"], salary["max_salary"]) if a is not None]


def monthly_vnd(salary: dict) -> Optional[float]:
    """The highest amount in VND per month, None if it cannot be converted."""
    rate = CURRENCY_RATES.get(salary["salary_currency"])
    unit = UNIT_RATES.get(salary["salary_unit_text"] or "Month")
    return max(_amounts(salary)) * rate * unit if _amounts(salary) and rate and unit else None


def is_plausible(salary: dict) -> bool:
    monthly = monthly_vnd(salary)
    return monthly is not None and PLAUSIBLE_MONTHLY_VND[0] <= monthly <= PLAUSIBLE_MONTHLY_VND[1]


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def quoted_currency(quote: str) -> Optional[str]:
    """The currency the quote is written in. "tr" wins over "$": VietnamWorks shows "$ 20tr-25tr"."""
    quote = _normalize(quote)
    if re.search(r"\d\s*(tr|triệu|trieu|củ)(?![a-zà-ỹ])|vnd|vnđ|₫|\dđ|đồng", quote):
        return "VND"
    return "USD" if re.search(r"\$|usd", quote) else None


MILLION = r"(?:triệu|trieu|tr|củ|million|mil|m)(?![a-zà-ỹ])"
THOUSAND = r"(?:nghìn|ngàn|k)(?![a-zà-ỹ])"


def quoted_amounts(quote: str) -> set[int]:
    """Every amount the numbers of the quote can stand for: "15-20tr" gives 15000000 and
    20000000 (and 15 and 20), "$2K8" gives 2800, "1,800$" gives 1800."""
    quote = _normalize(quote)
    scales = [1]
    if re.search(rf"\d\s*{MILLION}", quote):
        scales.append(1_000_000)
    if re.search(rf"\d\s*{THOUSAND}", quote):
        scales.append(1_000)

    # "2k8" = 2.8k, "15tr5" = 15.5tr
    values = [(float(f"{a}.{b}"), [1_000 if unit == "k" else 1_000_000])
              for a, unit, b in re.findall(r"(\d+)(k|tr)(\d)(?!\d)", quote)]
    for number in re.findall(r"\d+(?:[.,]\d+)*", quote):
        if re.fullmatch(r"\d{1,3}([.,]\d{3})+", number):
            values.append((float(re.sub(r"[.,]", "", number)), scales))  # thousands separators
        elif re.fullmatch(r"\d+([.,]\d+)?", number):
            values.append((float(number.replace(",", ".")), scales))
    return {round(value * scale) for value, value_scales in values for scale in value_scales}


PERIOD_WORDS = {
    "Hour": r"giờ|hour|\bhr\b|/h\b",
    "Day": r"ngày|\bday\b|daily",
    "Week": r"tuần|week",
    "Month": r"tháng|month",
    "Year": r"năm|year|annual|\byr\b",
    "Project": r"dự án|project",
}


def pay_period(old: dict, new: dict, quote: Optional[str]) -> str:
    """The model's pay period if the quote states it, else the stored one: without a word
    like "/năm" the model only guesses."""
    period = new["salary_unit_text"]
    if period and quote and re.search(PERIOD_WORDS[period], _normalize(quote)):
        return period
    return old["salary_unit_text"] or period or "Month"


def quote_supports(quote: Optional[str], salary: dict, text: str) -> bool:
    """True if the quote really is in the posting, is not in another currency, and states
    every amount."""
    if not quote or _normalize(quote) not in _normalize(text):
        return False
    if quoted_currency(quote) not in (None, salary["salary_currency"]):
        return False
    return set(_amounts(salary)) <= quoted_amounts(quote)


def review(old: dict, new: dict, quote: Optional[str], text: str) -> tuple[bool, str]:
    """Decide whether the salary read by the model may replace the stored one."""
    if not _amounts(new):
        return False, "no salary in the posting"
    if new == old:
        return False, "same as stored"
    if new["salary_currency"] is None:
        return False, "no currency"
    if len(_amounts(new)) == 2 and new["min_salary"] > new["max_salary"]:
        return False, "min above max"
    if is_plausible(old):
        ratio = (monthly_vnd(new) or 0) / monthly_vnd(old)
        if 1 / MIN_ERROR_FACTOR < ratio < MIN_ERROR_FACTOR:
            return False, "close to the stored salary"
    if not is_plausible(new):
        return False, "reading is not plausible"
    if not quote_supports(quote, new, text):
        return False, "not supported by the quote"
    return True, "quoted from the posting"


def parse_answer(raw: str) -> Optional[dict]:
    cleaned = tu.strip_thinking_block(raw or "")
    start = cleaned.find("{")
    if start == -1:
        return None
    try:
        answer = json.loads(repair_json(cleaned[start:]))
    except (ValueError, TypeError):
        return None
    return answer if isinstance(answer, dict) and "quote" in answer else None


def posting_text(row) -> str:
    return "\n".join(f"{col}: {row[col]}" for col in TEXT_COLS if col in row.index and tu.has_value(row[col]))


def build_prompt(text: str) -> str:
    template = tu.load_prompt("salary_check_prompt")
    if not template:
        raise FileNotFoundError("shared/salary_check_prompt.md is missing or empty")
    return template.replace("{posting}", text)


def _write(df: pd.DataFrame, idx, salary: dict) -> None:
    for field, value in salary.items():
        column = df[field]
        if column.dtype != object:
            # a numeric column stays numeric, None becomes NaN
            df[field] = column.astype(object if isinstance(value, str) else "float64")
        elif field in ("min_salary", "max_salary") and value is not None and column.map(lambda v: isinstance(v, str)).any():
            value = str(value)  # pyarrow cannot write a column that mixes strings and numbers
        df.at[idx, field] = value


def check_salaries(pool, df: pd.DataFrame, indices: list, log) -> dict:
    """Let the model read the salary of each row in `indices` that has one, and correct df
    in place. Never raises: without a usable answer the stored salary stays."""
    counts = {"checked": 0, "corrected": 0, "no_answer": 0}
    try:
        rows, prompts = [], []
        for idx in indices:
            old = read_salary(df.loc[idx])
            # no amount: nothing to check. Other currencies (JPY, EUR) are dropped later by uni_processor.py
            if not _amounts(old) or old["salary_currency"] is None:
                continue
            text = posting_text(df.loc[idx])
            prompt = build_prompt(text)
            if pool.count_chat_input_tokens(prompt) > pool.max_model_len - pool.max_output_tokens:
                log.warning(f"Salary check idx={idx}: prompt too long, salary kept")
                continue
            rows.append((idx, old, text))
            prompts.append(prompt)

        counts["checked"] = len(rows)
        answers = pool.generate_batch(prompts, json_schemas=[RESPONSE_SCHEMA] * len(prompts)) if prompts else []

        for (idx, old, text), raw in zip(rows, answers):
            answer = parse_answer(raw)
            if answer is None:
                counts["no_answer"] += 1
                log.warning(f"Salary check idx={idx}: no usable answer, salary kept")
                continue
            new, quote = read_salary(answer), answer.get("quote")
            new["salary_unit_text"] = pay_period(old, new, quote)
            accepted, reason = review(old, new, quote, text)
            # a rejected reading is only worth a line if it, or the stored salary, looks wrong
            if accepted or reason in ("no currency", "min above max", "not supported by the quote") or not is_plausible(old):
                log.info(
                    f"Salary check {df.at[idx, 'external_id']}: {'corrected' if accepted else 'kept'} ({reason}) | "
                    f"{list(old.values())} -> {list(new.values())} | quote: {quote!r}"
                )
            if accepted:
                _write(df, idx, new)
                counts["corrected"] += 1
    except Exception:
        log.error("Salary check stopped, the remaining salaries stay as they are", exc_info=True)
    log.info(f"Salary check done: {counts}")
    return counts
