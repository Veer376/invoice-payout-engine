"""Small helpers for comparing names and reading amounts out of messy text."""

from __future__ import annotations

import re
from decimal import Decimal

CURRENCIES = {
    "INR": r"₹|\bINR\b|\bRs\b\.?|\bRs\.?(?=\d)",
    "USD": r"\$|\bUSD\b",
    "EUR": r"€|\bEUR\b",
    "GBP": r"£|\bGBP\b",
    "AED": r"\bAED\b",
    "SGD": r"\bSGD\b",
}
ANY_CURRENCY = "|".join(CURRENCIES.values())

# 26560, 26,560, 1,26,560 and 450.00, but never part of a longer code or number.
NUMBER = r"(?:\d{1,3}(?:,\d{2,3})*,\d{3}|\d+)(?:\.\d+)?"
NUMBER_END = r"(?![\w%]|[-,.]\w)"
_STANDALONE = re.compile(rf"(?<![\w.,-])({NUMBER})(?:(?=x\b)|{NUMBER_END})", re.IGNORECASE)


def parse_amount(text: str | None) -> Decimal | None:
    """Turn "26,560" into 26560. Anything that is not a plain amount becomes None."""
    text = (text or "").strip()
    return Decimal(text.replace(",", "")) if re.fullmatch(NUMBER, text) else None


def amounts_in(line: str) -> set[Decimal]:
    """Every standalone number on a line. The 2026 inside PO-2026-001 does not count."""
    bare = re.sub(ANY_CURRENCY, " ", line, flags=re.IGNORECASE)
    return {Decimal(number.replace(",", "")) for number in _STANDALONE.findall(bare)}


def currencies_in(text: str) -> set[str]:
    return {code for code, marks in CURRENCIES.items() if re.search(marks, text, re.IGNORECASE)}


def name_key(name: str | None) -> str:
    """Compare names without caring about capitals, spaces or punctuation."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (name or "").casefold().replace("&", " and ")).split())


COMPANY_WORDS = {"private": "pvt", "p": "pvt", "limited": "ltd", "incorporated": "inc"}


def company_key(name: str | None) -> str:
    """Private Limited, Pvt. Ltd. and (P) Ltd are the same kind of company, written in three ways."""
    return " ".join(COMPANY_WORDS.get(word, word) for word in name_key(name).split())


def id_key(value: str | None) -> str:
    """BP-2026-0519, bp 2026 0519 and BP/2026/0519 are the same number."""
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())
