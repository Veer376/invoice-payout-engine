"""Check a reader's answer against the file it came from.

This runs on every reader, and it is what lets us use an AI at all: the AI may be
wrong, but it can't make up a value. "Helpfully" correcting file 07's total to
₹17,700 fails here, because ₹17,700 is nowhere in file 07.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal

from .models import Invoice
from .text import amounts_in, currencies_in

TEXT_FIELDS = ("vendor_name", "invoice_number", "po_number", "bank_account", "ifsc")


@dataclass(frozen=True)
class Verified:
    invoice: Invoice  # with every value that isn't in the file taken out
    found_on_line: dict[str, int]
    not_in_source: dict[str, str]


def verify(invoice: Invoice, text: str) -> Verified:
    lines = text.splitlines()
    found: dict[str, int] = {}
    missing: dict[str, str] = {}

    def keep(field: str, value: object) -> object | None:
        """Return the value if it is in the file, otherwise None."""
        if value is None:
            return None
        number = _line_with(value, field, lines)
        if number is None:
            missing[field] = str(value)
            return None
        found[field] = number
        return value

    checked = {name: keep(name, getattr(invoice, name)) for name in (*TEXT_FIELDS, "currency", "total")}
    items = tuple(
        replace(item, **{name: keep(f"items[{n}].{name}", getattr(item, name)) for name in ("description", "sku", "qty", "unit_price")})
        for n, item in enumerate(invoice.items)
    )
    taxes = tuple(tax for n, tax in enumerate(invoice.taxes) if keep(f"taxes[{n}]", tax) is not None)
    return Verified(replace(invoice, **checked, items=items, taxes=taxes), found, missing)


def _line_with(value: object, field: str, lines: list[str]) -> int | None:
    if isinstance(value, Decimal):
        test = lambda line: value in amounts_in(line)  # noqa: E731
    elif field == "currency":
        test = lambda line: value in currencies_in(line)  # noqa: E731
    else:
        words = r"\s+".join(re.escape(word) for word in str(value).split())
        # Whole values only: PO-2026-00 is not in "PO-2026-001", nor is INV-7 in "INV-7-B".
        pattern = re.compile(rf"(?<![A-Za-z0-9])(?<![A-Za-z0-9][-/]){words}(?![A-Za-z0-9]|[-/][A-Za-z0-9])", re.IGNORECASE)
        test = lambda line: bool(words and pattern.search(line))  # noqa: E731
    return next((n for n, line in enumerate(lines, start=1) if test(line)), None)
