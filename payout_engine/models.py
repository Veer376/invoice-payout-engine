"""The shapes that move from one step to the next."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

# The three possible answers for a file.
APPROVE = "AUTO_APPROVE"  # safe: goes into the payout ledger
HUMAN = "ESCALATE_TO_HUMAN"  # might be fine: a person has to look
REJECT = "REJECT"  # breaks a clear rule: not paid

# How one check ended. NOT_RUN is its own answer, because "we couldn't check it"
# must never be mistaken for "it was fine".
PASS = "pass"
FAIL = "fail"
NOT_RUN = "not_run"


@dataclass(frozen=True)
class LineItem:
    """One row on the bill: what was sold, how many, and at what price.

    File 01 has two of them: 20 boxes of bolts at ₹800, and 10 boxes of washers at ₹400.
    Prices are Decimal and not float, because floats make small rounding mistakes with money.
    """

    description: str | None  # the name in words: "Stainless M8 Bolts (Box of 100)"
    sku: str | None  # the product's short code: "BOLT-M8". Names get spelled in many ways, a code doesn't
    qty: Decimal | None  # how many: 20
    unit_price: Decimal | None  # the price of one, before tax: 800


@dataclass(frozen=True)
class Invoice:
    """What a reader found in one file. None means "not written, or not readable"."""

    is_invoice: bool = True
    vendor_name: str | None = None  # who sends the bill and wants the money
    invoice_number: str | None = None  # the vendor's number for this bill. We use it to spot duplicates
    po_number: str | None = None  # the purchase order: our own order that this bill belongs to
    currency: str | None = None
    items: tuple[LineItem, ...] = ()
    # Each tax amount as it is written: one for GST or IGST, two for CGST + SGST. In rupees, not percent.
    taxes: tuple[Decimal, ...] = ()
    total: Decimal | None = None  # what we are asked to pay: all items + GST
    bank_account: str | None = None  # only compared with our record. We never pay to this one
    ifsc: str | None = None  # the code of the bank branch
    gives_orders: bool = False  # the reader saw text that tries to steer the decision

    @property
    def gst(self) -> Decimal | None:
        """The whole tax. Readers only copy the parts, so the adding up stays in code."""
        return sum(self.taxes, Decimal(0)) if self.taxes else None


# What each broken rule leads to. This table is the whole policy: a reason code
# that is not listed here cannot be raised.
#
# REJECT only when our own records already say no: unknown or suspended vendor, closed PO,
# duplicate. If a person could still say yes, it goes to HUMAN, because nobody looks at a
# rejected invoice again.
#
# CHANGE, 28 Dec 2026: the four codes marked CHANGE were REJECT, now a person decides. It may be
# a bad scan, a typo, or extra goods that somebody agreed to. Bala's articles draw the same line:
# - more than ordered, or not the agreed price:
#   https://studio.appliedai.club/blog/ai-invoice-processing#the-exception-taxonomy-and-who-can-close-each-one
# - "a total that does not reconcile":
#   https://studio.appliedai.club/blog/invoice-document-ai#which-failure-can-your-team-absorb
ACTIONS = {
    # Readable invoice (README rule 7)
    "NOT_AN_INVOICE": REJECT,
    "DOC_TYPE_UNCLEAR": HUMAN,
    "MISSING_REQUIRED_FIELDS": HUMAN,
    "VALUE_NOT_IN_SOURCE": HUMAN,
    "INVALID_AMOUNT": HUMAN,
    # Vendor and bank (rules 1 and 2)
    "VENDOR_NOT_FOUND": REJECT,
    "VENDOR_NOT_ACTIVE": REJECT,
    "BANK_DETAILS_MISMATCH": HUMAN,
    # Purchase order (rule 3)
    "PO_NOT_FOUND": REJECT,
    "PO_WRONG_VENDOR": REJECT,
    "PO_NOT_OPEN": REJECT,
    "PO_CURRENCY_MISMATCH": HUMAN,
    "ITEM_NOT_ON_PO": HUMAN,
    "QTY_EXCEEDS_PO": HUMAN,  # CHANGE
    "PRICE_EXCEEDS_PO": HUMAN,  # CHANGE
    "GST_RATE_MISMATCH": HUMAN,
    "TOTAL_EXCEEDS_PO": HUMAN,  # CHANGE
    "PO_OVERBILLED": HUMAN,
    # Arithmetic, currency, duplicates, cap (rules 4, 5 and 6)
    "TOTAL_MISMATCH": HUMAN,  # CHANGE
    "CURRENCY_NOT_INR": HUMAN,
    "DUPLICATE_ALREADY_PAID": REJECT,
    "DUPLICATE_IN_BATCH": REJECT,
    "POSSIBLE_DUPLICATE": HUMAN,
    "OVER_AUTO_APPROVAL_CAP": HUMAN,
    # Not in the README's rules, but never safe to pay
    "PROMPT_INJECTION_SUSPECTED": HUMAN,
    "CHECKS_INCOMPLETE": HUMAN,
    "READER_FAILED": HUMAN,
    "PROCESSING_ERROR": HUMAN,
}


class ReaderError(Exception):
    """The reader has no usable answer for this file. The file goes to a human."""


class ReaderSetupError(Exception):
    """The reader can't work for any file, for example because the key is wrong. The run stops."""


@dataclass(frozen=True)
class Reason:
    code: str
    evidence: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.code not in ACTIONS:
            raise ValueError(f"Unknown reason code: {self.code}")

    @property
    def action(self) -> str:
        return ACTIONS[self.code]


@dataclass(frozen=True)
class CheckResult:
    check: str
    readme_rule: int | None
    status: str
    reasons: tuple[Reason, ...] = ()
