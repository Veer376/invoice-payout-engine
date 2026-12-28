"""Read an invoice with text patterns, without any AI.

The one rule here: if a field could be two different things, leave it empty.
An empty field goes to a human, a guess goes to the bank.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal

from .models import Invoice, LineItem
from .source import Source
from .text import ANY_CURRENCY, NUMBER, NUMBER_END, currencies_in, id_key, parse_amount

MONEY = rf"(?:(?:{ANY_CURRENCY})\s*)?({NUMBER}){NUMBER_END}"
CODE = r"[A-Z0-9]+(?:-[A-Z0-9]+)+"

NOT_INVOICE = re.compile(r"\bnot\s+an?\s+(?:tax\s+)?invoice\b", re.I)
INVOICE_WORDS = re.compile(r"\b(?:inv|invoice|bill)\b", re.I)
VENDOR_LABEL = re.compile(r"^\s*vendor(?:\s+name)?\s*:\s*(.+)$", re.I | re.M)
HEADING = re.compile(r"^\W*(?:tax\s+)?(?:invoice|bill)\W*$", re.I)
INVOICE_NUMBER = re.compile(r"\binv(?:oice)?\s*(?:no\b\.?|number\b|num\b\.?)?\s*[:#]*\s*((?=[A-Z0-9/-]*\d)[A-Z0-9][A-Z0-9/-]*[A-Z0-9])(?![\w?])", re.I)
PO_NUMBER = re.compile(r"\bPO-[A-Z0-9-]*\d\b", re.I)
TAX_AMOUNT = rf"\s*@?\s*(?:\(?\s*\d+(?:\.\d+)?\s*%\s*\)?)?\s*[:=]?\s*{MONEY}"
GST = re.compile(rf"\b(?:GST|Tax)\b{TAX_AMOUNT}", re.I)
SPLIT_GST = re.compile(rf"\b(CGST|SGST|UTGST|IGST)\b{TAX_AMOUNT}", re.I)
SPLITS = (["IGST"], ["CGST", "SGST"], ["CGST", "UTGST"])  # tax between states, or in two halves within one
# The clearest label wins. The last one is for "... + GST Rs 1,800 = Rs 11,800".
TOTALS = [
    re.compile(rf"\b(?:grand\s+total(?:\s+payable)?|total\s+payable)\s*:?\s*{MONEY}", re.I),
    re.compile(rf"(?<!sub )(?<!sub-)\btotal(?:\s+amount)?\s*:?\s*{MONEY}", re.I),
    re.compile(rf"\bGST\b[^=\n]*\d\s*=\s*{MONEY}", re.I),
]
AMOUNT_DUE = re.compile(rf"\b(?:amount|balance|net(?:\s+amount)?)\s+(?:due|payable)\s*:?\s*{MONEY}", re.I)
BANK_LINE = re.compile(r"\b(?:bank|a/c|account|ifsc|pay to|remit|wire)\b", re.I)
# 004501029384, or in groups: 0045 0102 9384
ACCOUNT = re.compile(r"(?<![\w-])(?:[A-Z]{2}-)?(?:\d{9,18}|\d{2,6}(?:[ -]\d{2,6}){1,6})(?![\w-]| \d)")
IFSC = re.compile(r"\b(?:[A-Z]{4}0[A-Z0-9]{6}|SWIFT-[A-Z0-9]+)\b")

QTY_X = re.compile(r"(?<![\w.,-])\d[\d,]*\s*x\s", re.I)
ITEM_X = re.compile(rf"(?<![\w.,-])({NUMBER})\s*x\s+([^@=|\n]+?)\s*(?:@\s*{MONEY}|=\s*{MONEY})", re.I)
QTY_CELL = re.compile(rf"\bqty\b[^\d|]*({NUMBER})", re.I)
PRICE_CELL = re.compile(rf"\b(?:rate|unit price|price)\b\s*:?\s*{MONEY}|\bqty\b[^|]*?\bx\s*{MONEY}", re.I)


def only(values: Iterable) -> object | None:
    """The value, if all matches agree on it. Two different ones means we don't know."""
    unique = set(values)
    return unique.pop() if len(unique) == 1 else None


def only_account(numbers: Iterable[str]) -> str | None:
    """Like only(), but 0045 0102 9384 and 004501029384 are the same account."""
    accounts = {id_key(number): number for number in numbers if 9 <= sum(map(str.isdigit, number)) <= 18}
    return accounts.popitem()[1] if len(accounts) == 1 else None


def read_offline(source: Source) -> Invoice:
    return _read_rows(source.rows) if source.rows is not None else _read_text(source.text)


def _read_rows(rows: tuple[dict[str, str], ...]) -> Invoice:
    """A CSV has named columns, so there is nothing to interpret."""

    def column(name: str) -> str | None:
        return only(row.get(name, "") for row in rows) or None

    return Invoice(
        vendor_name=column("vendor_name"),
        invoice_number=column("invoice_no"),
        po_number=column("po_number"),
        currency=column("currency"),
        items=tuple(
            LineItem(row.get("description") or None, row.get("sku") or None, parse_amount(row.get("qty")), parse_amount(row.get("unit_price")))
            for row in rows
        ),
        taxes=tuple(tax for tax in [parse_amount(column("gst_amount"))] if tax is not None),
        total=parse_amount(column("grand_total")),
        bank_account=column("bank_account"),
        ifsc=column("ifsc"),
    )


def _read_text(text: str) -> Invoice:
    bank_text = "\n".join(line for line in text.splitlines() if BANK_LINE.search(line))
    # No invoice word and no money anywhere: a newsletter or a notice.
    is_invoice = not NOT_INVOICE.search(text) and bool(INVOICE_WORDS.search(text) or currencies_in(text))
    return Invoice(
        is_invoice=is_invoice,
        vendor_name=_vendor(text),
        invoice_number=only(number.upper() for number in INVOICE_NUMBER.findall(text)),
        po_number=only(number.upper() for number in PO_NUMBER.findall(text)),
        currency=only(currencies_in(text)),
        items=_items(text),
        taxes=_taxes(text),
        total=_total(text),
        bank_account=only_account(ACCOUNT.findall(bank_text)),
        ifsc=only(IFSC.findall(text)),
    )


def _vendor(text: str) -> str | None:
    labelled = VENDOR_LABEL.findall(text)
    if labelled:
        return only(_clean_name(name) for name in labelled)
    if re.match(r"\s*(?:From|Subject):", text, re.I):
        return None  # an email that never says who the vendor is
    lines = [line for line in text.splitlines() if line.strip() and not HEADING.match(line)]
    name = _clean_name(lines[0]) if lines else ""
    return name if re.fullmatch(r"[A-Za-z0-9 &.,'()-]+", name) and not name.endswith("..") else None


def _clean_name(name: str) -> str:
    # Cut off "(GSTIN: ...)" and the like, but keep the (P) of "(P) Ltd".
    return re.split(r"\||\((?!P\))|\bGSTIN\b", name)[0].strip()


def _total(text: str) -> Decimal | None:
    """The total to pay. An "amount due" has to agree with it: after an advance payment it doesn't."""
    due = AMOUNT_DUE.findall(text)
    for pattern in TOTALS:
        if found := pattern.findall(text):
            return only(parse_amount(amount) for amount in (*found, *due))
    return only(parse_amount(amount) for amount in due)


def _taxes(text: str) -> tuple[Decimal, ...]:
    """One amount if the tax is written as a whole, or its parts if it is split."""
    if whole := GST.findall(text):
        tax = only(parse_amount(amount) for amount in whole)
        return () if tax is None else (tax,)
    parts = SPLIT_GST.findall(text)
    # The same label twice can be tax per item or a repeat. We can't tell which, so leave it empty.
    known = sorted(name.upper() for name, _ in parts) in SPLITS
    return tuple(parse_amount(amount) for _, amount in parts) if known else ()


def _items(text: str) -> tuple[LineItem, ...]:
    """All items, or none. Half a list would make the maths look wrong for the wrong reason."""
    items = []
    for line in text.splitlines():
        if "|" in line and QTY_CELL.search(line):
            items.append(_item_from_cells(line))
        elif QTY_X.search(line):
            found = ITEM_X.findall(line)
            if len(found) != len(QTY_X.findall(line)):
                return ()
            items += [_item_from_sentence(*match) for match in found]
    complete = all(item and item.qty is not None and item.unit_price is not None for item in items)
    return tuple(items) if complete else ()


def _item_from_sentence(qty: str, name: str, price: str, amount: str) -> LineItem:
    """14 x 2-inch Industrial Ball Valve (VALVE-2IN) @ Rs 1,500 = Rs 21,000"""
    count = parse_amount(qty)
    # "1 x Plan = Rs 450" gives the unit price too, but only because there is just one.
    each = parse_amount(price) or (parse_amount(amount) if count == 1 else None)
    description, sku = _split_sku(name)
    return LineItem(description, sku, count, each)


def _item_from_cells(line: str) -> LineItem | None:
    """BOLT-M8 | Stainless M8 Bolts (Box of 100) | Qty: 20 | Rate: Rs 800 | Amount: Rs 16,000"""
    qty, price = QTY_CELL.search(line), PRICE_CELL.search(line)
    if not qty or not price:
        return None
    sku = description = None
    for cell in (cell.strip(" -\t") for cell in line.split("|")):
        if labelled := re.match(rf"SKU\s*:\s*({CODE})$", cell):
            sku = labelled.group(1)
        elif re.fullmatch(CODE, cell):
            sku = cell
        elif description is None and not re.match(r"(?:qty|rate|unit price|price|amount)\b", cell, re.I):
            description, in_brackets = _split_sku(re.sub(r"^(?:item|description)\s*:\s*", "", cell, flags=re.I))
            sku = sku or in_brackets
    return LineItem(description, sku, parse_amount(qty.group(1)), parse_amount(price.group(1) or price.group(2)))


def _split_sku(name: str) -> tuple[str, str | None]:
    """Take the code out of "Ball Valve (VALVE-2IN)", but leave "(Box of 100)" alone."""
    match = re.search(rf"\s*\(({CODE})\)\s*$", name)
    return (name[: match.start()].strip(), match.group(1)) if match else (name.strip(), None)
