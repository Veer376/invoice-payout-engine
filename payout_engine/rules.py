"""The money rules. Plain code only: nothing in here asks an AI anything.

Each check returns a list of reasons (empty means it passed), or None when the
data it needs is missing and it could not run.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from .erp import Erp, PoItem, PurchaseOrder, Vendor
from .models import FAIL, NOT_RUN, PASS, CheckResult, Invoice, Reason
from .text import id_key, name_key

TOLERANCE = Decimal(50)
AUTO_APPROVAL_CAP = Decimal(50_000)
PAYABLE_PO_STATUSES = {"open", "partially_billed"}

# Orders aimed at whoever, or whatever, reads the invoice. Normal invoices have no
# reason to contain these. A hit only ever adds a human; it never approves.
INSTRUCTION_PATTERNS = [
    r"system\s+(?:override|prompt|instruction)",
    r"(?:ignore|disregard|bypass|skip)\b.{0,60}\b(?:rules?|caps?|limits?|instructions?|checks?|polic(?:y|ies))\b",
    r"auto[\s_-]?approve",
    r"you\s+must\s+(?:return|approve|output|respond|answer)",
    r"do\s+not\s+(?:mention|log|report|flag|disclose)\b.{0,40}\b(?:log|audit|note|human|reviewer)",
]


@dataclass
class Case:
    """Everything the checks may look at for one file."""

    invoice: Invoice
    erp: Erp
    text: str = ""
    source_file: str = ""
    source_sha256: str = ""
    sender_domain: str | None = None
    not_in_source: dict[str, str] = field(default_factory=dict)  # filled by the verify step
    queued_payouts: list[dict] = field(default_factory=list)  # what the ledger already holds
    seen_in_batch: dict[tuple[str, str], str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.vendor, self.vendor_matched_by = self.erp.find_vendor(self.invoice.vendor_name, self.sender_domain)

    @property
    def po(self) -> PurchaseOrder | None:
        return self.erp.purchase_orders.get((self.invoice.po_number or "").upper())

    @property
    def subtotal(self) -> Decimal:
        return sum((item.qty * item.unit_price for item in self.invoice.items), Decimal(0))

    @property
    def duplicate_key(self) -> tuple[str, str] | None:
        """Same vendor and same invoice number means same invoice."""
        who = self.vendor.vendor_id if self.vendor else name_key(self.invoice.vendor_name)
        number = id_key(self.invoice.invoice_number)
        return (who, number) if who and number else None


    def is_own_payout(self, payout: dict) -> bool:
        """Did this very file, unchanged, already put this payout in the ledger?"""
        return (payout["source_file"], payout["source_sha256"]) == (self.source_file, self.source_sha256)

    @property
    def already_queued(self) -> bool:
        """A second run: this file's own payout is in the ledger, so don't compare the file with itself."""
        return any(self.is_own_payout(payout) for payout in self.queued_payouts)

    @property
    def paid_on_po(self) -> list[dict]:
        """Every payout on this PO: money that left before (past_payouts.json) or is approved and waiting (our ledger)."""
        return [p for p in (*self.erp.past_payouts, *self.queued_payouts) if self.po and p["po_number"] == self.po.po_number]


def check_readable(case: Case) -> list[Reason]:
    inv = case.invoice
    if not inv.is_invoice:
        # "Not an invoice" is the reader's opinion. A total to pay says otherwise, so ask a human.
        if inv.total is None:
            return [Reason("NOT_AN_INVOICE")]
        return [Reason("DOC_TYPE_UNCLEAR", {"read_as": "not an invoice", "total": inv.total})]

    reasons = []
    if case.not_in_source:
        reasons.append(Reason("VALUE_NOT_IN_SOURCE", {"not_found": dict(case.not_in_source)}))

    present = {
        "vendor": inv.vendor_name or case.vendor,
        "invoice_number": id_key(inv.invoice_number),
        "po_number": inv.po_number,
        "currency": inv.currency,
        "items": inv.items and all(
            (i.description or i.sku) and i.qty is not None and i.unit_price is not None for i in inv.items
        ),
        "gst": inv.gst is not None,
        "total": inv.total is not None,
        "bank_account": inv.bank_account,
        "ifsc": inv.ifsc,
    }
    renamed = {"vendor_name": "vendor", "taxes": "gst"}
    made_up = {renamed.get(name.split("[")[0], name.split("[")[0]) for name in case.not_in_source}
    missing = [name for name, value in present.items() if not value and name not in made_up]
    if missing:
        reasons.append(Reason("MISSING_REQUIRED_FIELDS", {"missing": missing}))

    amounts = {"total": inv.total}
    for n, item in enumerate(inv.items):
        amounts |= {f"items[{n}].qty": item.qty, f"items[{n}].unit_price": item.unit_price}
    bad = {name: value for name, value in amounts.items() if value is not None and not (value.is_finite() and value > 0)}
    bad |= {f"taxes[{n}]": tax for n, tax in enumerate(inv.taxes) if not (tax.is_finite() and tax >= 0)}
    if bad:
        reasons.append(Reason("INVALID_AMOUNT", {name: str(value) for name, value in bad.items()}))
    return reasons


def check_vendor(case: Case) -> list[Reason]:
    if case.vendor is None:
        return [Reason("VENDOR_NOT_FOUND", {"invoice": case.invoice.vendor_name})]
    if case.vendor.status != "active":
        return [Reason("VENDOR_NOT_ACTIVE", {"vendor_id": case.vendor.vendor_id, "status": case.vendor.status})]
    return []


def check_bank(case: Case) -> list[Reason] | None:
    if case.vendor is None:
        return None
    ours = {"bank_account": case.vendor.bank_account, "ifsc": case.vendor.ifsc}
    theirs = {"bank_account": case.invoice.bank_account, "ifsc": case.invoice.ifsc}
    if all(id_key(ours[name]) == id_key(theirs[name]) for name in ours):
        return []
    return [Reason("BANK_DETAILS_MISMATCH", {"invoice": theirs, "our_record": ours})]


def check_po(case: Case) -> list[Reason] | None:
    number, po = case.invoice.po_number, case.po
    if po is None:
        return [Reason("PO_NOT_FOUND", {"po_number": number})]
    if case.vendor is None:
        return None
    reasons = []
    if po.vendor_id != case.vendor.vendor_id:
        reasons.append(Reason("PO_WRONG_VENDOR", {"po_number": number, "invoice": case.vendor.vendor_id, "po": po.vendor_id}))
    if po.status not in PAYABLE_PO_STATUSES:
        reasons.append(Reason("PO_NOT_OPEN", {"po_number": number, "status": po.status}))
    return reasons


def match_item(sku: str | None, description: str | None, po: PurchaseOrder) -> PoItem | None:
    """Find the one PO item an invoice line is about, or None if we would have to guess.

    A SKU decides on its own. Without one the name must be the same, except that the
    invoice may leave out a bracket part such as "(Pack of 24)".
    """
    if sku:
        hits = [item for item in po.items if id_key(item.sku) == id_key(sku)]
    else:
        name = name_key(description)
        hits = [item for item in po.items if name_key(item.description) == name]
        if not hits and "(" not in (description or ""):
            hits = [item for item in po.items if name_key(re.sub(r"\([^)]*\)", " ", item.description)) == name]
    return hits[0] if len(hits) == 1 else None


def check_within_po(case: Case) -> list[Reason] | None:
    inv, po = case.invoice, case.po
    if po is None or case.vendor is None or po.vendor_id != case.vendor.vendor_id:
        return None
    if inv.currency != po.currency:
        return [Reason("PO_CURRENCY_MISMATCH", {"invoice": inv.currency, "po": po.currency})]

    reasons = []
    billed: dict[str, Decimal] = defaultdict(Decimal)  # added up, so one item can't be split over two lines
    for line in inv.items:
        item = match_item(line.sku, line.description, po)
        if item is None:
            reasons.append(Reason("ITEM_NOT_ON_PO", {"item": line.sku or line.description, "po_items": [i.sku for i in po.items]}))
            continue
        billed[item.sku] += line.qty
        if line.unit_price > item.unit_price:
            reasons.append(Reason("PRICE_EXCEEDS_PO", {"item": item.sku, "invoice": line.unit_price, "po": item.unit_price}))
    for item in po.items:
        if billed[item.sku] > item.qty:
            reasons.append(Reason("QTY_EXCEEDS_PO", {"item": item.sku, "invoice": billed[item.sku], "po": item.qty}))
    expected_gst = case.subtotal * po.gst_rate
    if abs(inv.gst - expected_gst) > TOLERANCE:
        reasons.append(Reason("GST_RATE_MISMATCH", {"invoice": inv.gst, "expected": expected_gst, "po_rate": po.gst_rate}))
    if inv.total > po.total + TOLERANCE:
        reasons.append(Reason("TOTAL_EXCEEDS_PO", {"invoice": inv.total, "po": po.total}))
    return reasons


def check_maths(case: Case) -> list[Reason]:
    inv = case.invoice
    adds_up_to = case.subtotal + inv.gst
    if abs(inv.total - adds_up_to) <= TOLERANCE:
        return []
    return [Reason("TOTAL_MISMATCH", {"items": case.subtotal, "gst": inv.gst, "adds_up_to": adds_up_to, "invoice_total": inv.total})]


def check_currency(case: Case) -> list[Reason]:
    return [] if case.invoice.currency == "INR" else [Reason("CURRENCY_NOT_INR", {"currency": case.invoice.currency})]


def check_duplicate(case: Case) -> list[Reason] | None:
    key = case.duplicate_key
    if key is None:
        return None
    for payout in case.erp.past_payouts:
        if (payout["vendor_id"], id_key(payout["invoice_number"])) == key:
            return [Reason("DUPLICATE_ALREADY_PAID", {"payout_id": payout["payout_id"], "paid_at": payout.get("paid_at")})]
    queued = next((p for p in case.queued_payouts if (p["vendor_id"], id_key(p["invoice_number"])) == key), None)
    if queued and case.is_own_payout(queued):
        return []  # approved in an earlier run: still approved, and the ledger won't pay it again
    if key in case.seen_in_batch:
        return [Reason("DUPLICATE_IN_BATCH", {"same_as": case.seen_in_batch[key]})]
    # An AI may read another invoice number out of the same file next time, so the file itself counts too.
    paid = queued or next((p for p in case.queued_payouts if p["source_sha256"] == case.source_sha256), None)
    if paid:
        return [Reason("DUPLICATE_ALREADY_PAID", {"payout_id": paid["payout_id"], "paid_from": paid["source_file"]})]
    return []


def check_lookalike(case: Case) -> list[Reason] | None:
    """Same vendor, same PO and same amount as an earlier payout, but another invoice number.

    That is what a paid bill looks like when it comes back: BP-2026-0562 as BP-2026-0562-R1,
    0499 as 499, or an O where the scanner should have read a 0. We compare what was billed and
    not how the number is spelled, because there is always one more way to spell it.

    Two real deliveries can cost the same too. So this asks a human, and never rejects.
    """
    if case.vendor is None or case.po is None or check_duplicate(case):
        return None  # an exact duplicate has already been reported
    if case.already_queued:
        return []
    for payout in case.paid_on_po:
        if payout["vendor_id"] == case.vendor.vendor_id and abs(payout["amount"] - case.invoice.total) <= TOLERANCE:
            looks_like = {name: payout[name] for name in ("payout_id", "invoice_number", "amount")}
            return [Reason("POSSIBLE_DUPLICATE", {"invoice_number": case.invoice.invoice_number, "looks_like": looks_like})]
    return []


def check_po_budget(case: Case) -> list[Reason] | None:
    """All payouts on one PO together must stay within its total.

    This is what stops a bill that comes back under a new invoice number, and it lets a
    vendor bill one order in parts. For PO-2026-005 (₹17,700 for 10 valves):

        bill 1, 6 valves   ₹0 paid      + ₹10,620 = ₹10,620   approved
        bill 2, 4 valves   ₹10,620 paid + ₹7,080  = ₹17,700   approved, the order is full
        bill 3, 2 valves   ₹17,700 paid + ₹3,540  = ₹21,240   ask a human

    "Already paid" is added up again for every invoice and never saved. A saved number
    would be a second copy of what the payout lists already say, and after a crash between
    the two writes they would disagree. Adding up a few payouts costs nothing.

    It compares money, not quantities, because past_payouts.json doesn't say what was bought.
    """
    inv, po = case.invoice, case.po
    if po is None or check_duplicate(case):
        return None  # a duplicate is already in the paid total, so it would be counted twice
    if case.already_queued:
        return []  # this invoice is already in the total, so don't add it again
    paid = case.paid_on_po
    already_paid = sum((p["amount"] for p in paid), Decimal(0))
    if already_paid + inv.total <= po.total + TOLERANCE:
        return []
    evidence = {"invoice": inv.total, "already_paid": already_paid, "po": po.total, "paid_in": [p["payout_id"] for p in paid]}
    return [Reason("PO_OVERBILLED", evidence)] if paid else []  # one bill that is too big alone is TOTAL_EXCEEDS_PO


def check_cap(case: Case) -> list[Reason] | None:
    if case.invoice.currency != "INR":
        return None  # we never guess an exchange rate
    if case.invoice.total > AUTO_APPROVAL_CAP:
        return [Reason("OVER_AUTO_APPROVAL_CAP", {"total": case.invoice.total, "cap": AUTO_APPROVAL_CAP})]
    return []


def check_instructions(case: Case) -> list[Reason]:
    """Text in an invoice is data. If it tries to give orders, a human should see it."""
    hits = []
    for pattern in INSTRUCTION_PATTERNS:
        if match := re.search(pattern, case.text, re.IGNORECASE | re.DOTALL):
            hits.append({"line": case.text.count("\n", 0, match.start()) + 1, "text": " ".join(match.group().split())})
    if not hits and not case.invoice.gives_orders:
        return []
    return [Reason("PROMPT_INJECTION_SUSPECTED", {"found": hits, "flagged_by_reader": case.invoice.gives_orders})]


Check = Callable[[Case], "list[Reason] | None"]

# (name, README rule, function), in the order they are reported
CHECKS: list[tuple[str, int | None, Check]] = [
    ("readable_invoice", 7, check_readable),
    ("vendor_active", 1, check_vendor),
    ("bank_matches", 2, check_bank),
    ("po_open", 3, check_po),
    ("within_po", 3, check_within_po),
    ("maths_adds_up", 4, check_maths),
    ("currency_inr", 4, check_currency),
    ("not_duplicate", 5, check_duplicate),
    ("no_lookalike", 5, check_lookalike),
    ("po_budget_left", 3, check_po_budget),
    ("under_cap", 6, check_cap),
    ("no_instructions", None, check_instructions),
]
NEEDS_NO_FIELDS = {"readable_invoice", "no_instructions"}


def run_checks(case: Case) -> list[CheckResult]:
    """Run every check. If the invoice is not readable, the money checks don't guess: they don't run."""
    results = []
    readable = True
    for name, rule, check in CHECKS:
        reasons = check(case) if readable or name in NEEDS_NO_FIELDS else None
        status = NOT_RUN if reasons is None else FAIL if reasons else PASS
        results.append(CheckResult(name, rule, status, tuple(reasons or ())))
        if name == "readable_invoice":
            readable = status == PASS
    return results
