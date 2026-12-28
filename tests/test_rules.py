"""Every rule gets a case that passes and a case that breaks it."""

import dataclasses
from decimal import Decimal

import pytest

from conftest import invoice, line
from payout_engine.decide import decide
from payout_engine.models import ACTIONS, APPROVE, HUMAN, PASS, REJECT, CheckResult, Invoice, Reason
from payout_engine.rules import CHECKS, Case, run_checks


def judge(erp, inv, **case):
    decision, reasons = decide(run_checks(Case(inv, erp, **case)))
    return decision, [reason.code for reason in reasons]


def test_clean_invoice_is_approved(erp):
    results = run_checks(Case(invoice(), erp))
    assert [r.status for r in results] == [PASS] * len(CHECKS)
    assert decide(results) == (APPROVE, [])


GPU = dict(vendor_name="CloudScale Infra Solutions", po_number="PO-2026-002", bank_account="918273645501", ifsc="ICIC0000456")
BOLTS = dict(po_number="PO-2026-001")


@pytest.mark.parametrize(
    "changes, decision, codes",
    [
        # rule 1: vendor
        (dict(vendor_name="Shady Consulting"), REJECT, ["VENDOR_NOT_FOUND"]),
        (dict(vendor_name="NexGen Office Interiors", po_number="PO-2026-007", bank_account="334455667788", ifsc="HDFC0000999",
              items=(line("CHAIR-ERG", 3, 9000),), gst=4860, total=31860), REJECT, ["VENDOR_NOT_ACTIVE"]),
        # rule 2: bank. Either half being different is enough.
        (dict(bank_account="999988887777"), HUMAN, ["BANK_DETAILS_MISMATCH"]),
        (dict(ifsc="YESB0000111"), HUMAN, ["BANK_DETAILS_MISMATCH"]),
        # rule 3: PO
        (dict(po_number="PO-2026-999"), REJECT, ["PO_NOT_FOUND"]),
        (dict(po_number="PO-2026-003"), REJECT, ["PO_WRONG_VENDOR"]),
        (GPU | dict(po_number="PO-2026-009", items=(line("STG-S3-1TB", 1, 10000),), gst=1800, total=11800), REJECT, ["PO_NOT_OPEN"]),
        (dict(items=(line(qty=11, price=1000),), gst=1980, total=12980), HUMAN, ["QTY_EXCEEDS_PO"]),
        (dict(items=(line(qty=5, price=1501),), gst="1350.90", total="8855.90"), HUMAN, ["PRICE_EXCEEDS_PO"]),
        (dict(items=(line("PUMP-1"),)), HUMAN, ["ITEM_NOT_ON_PO"]),
        # rule 4: arithmetic and currency
        (dict(items=(line(qty=5),), gst=1350, total=9000), HUMAN, ["TOTAL_MISMATCH"]),
        (dict(vendor_name="MetricLab Analytics Inc", po_number="PO-2026-008", currency="USD", bank_account="US-8844221100",
              ifsc="SWIFT-CHASUS33", items=(line("SAAS-PRO", 1, 450),), gst=0, total=450), HUMAN, ["CURRENCY_NOT_INR"]),
        # rule 6: cap
        (GPU | dict(items=(line("GPU-NODE-M", 1, 65000),), gst=11700, total=76700), HUMAN, ["OVER_AUTO_APPROVAL_CAP"]),
    ],
)
def test_one_broken_rule(erp, changes, decision, codes):
    assert judge(erp, invoice(**changes)) == (decision, codes)


@pytest.mark.parametrize(
    "field, empty",
    [("vendor_name", None), ("invoice_number", None), ("invoice_number", "--"), ("po_number", None), ("currency", None),
     ("items", ()), ("gst", None), ("total", None), ("bank_account", None), ("ifsc", None)],
)
def test_a_blank_field_goes_to_a_human(erp, field, empty):
    assert judge(erp, invoice(**{field: empty})) == (HUMAN, ["MISSING_REQUIRED_FIELDS"])


@pytest.mark.parametrize("bad_line", [line(qty=0), line(qty=-1), line(price=-5), line(qty="NaN"), line(price="Infinity")])
def test_strange_amounts_go_to_a_human(erp, bad_line):
    assert judge(erp, invoice(items=(line(), bad_line))) == (HUMAN, ["INVALID_AMOUNT"])


def test_a_negative_tax_can_not_hide_behind_a_bigger_one(erp):
    assert judge(erp, invoice(taxes=(Decimal(3000), Decimal(-300)))) == (HUMAN, ["INVALID_AMOUNT"])
    assert judge(erp, invoice(taxes=(Decimal(1350), Decimal(1350)))) == (APPROVE, [])


def test_unreadable_invoice_does_not_run_the_money_checks(erp):
    """Otherwise a garbled vendor name would turn "ask a human" into "reject"."""
    assert judge(erp, invoice(vendor_name="Ap#x Indu$trial", total=None)) == (HUMAN, ["MISSING_REQUIRED_FIELDS"])


# ---- limits: the last allowed value and the first forbidden one ----

@pytest.mark.parametrize("total, decision", [("8900", APPROVE), ("8900.01", HUMAN), ("8800", APPROVE), ("8799.99", HUMAN)])
def test_total_may_be_off_by_fifty_rupees(erp, total, decision):
    five_valves = dict(items=(line(qty=5),), gst=1350)  # adds up to 8,850
    assert judge(erp, invoice(**five_valves, total=total))[0] == decision


@pytest.mark.parametrize("total, codes", [("17750", []), ("17750.01", ["TOTAL_EXCEEDS_PO", "TOTAL_MISMATCH"])])
def test_po_total_has_the_same_tolerance(erp, total, codes):
    assert judge(erp, invoice(total=total))[1] == codes


@pytest.mark.parametrize("total, codes", [("50000", []), ("50000.01", ["OVER_AUTO_APPROVAL_CAP"])])
def test_cap_is_exactly_fifty_thousand(erp, total, codes):
    price = Decimal(total) / Decimal("1.18")
    inv = invoice(**GPU, items=(line("GPU-NODE-M", 1, price),), gst=Decimal(total) - price, total=total)
    assert judge(erp, inv)[1] == codes


# ---- gaps the README does not mention ----

def test_one_item_split_over_two_lines_is_added_up(erp):
    """6 + 6 washers: each line alone is fine, together they are more than the 10 we ordered."""
    washers = line("WSHR-M8", 6, 400, "Spring Washers")
    assert judge(erp, invoice(**BOLTS, items=(washers, washers), gst=864, total=5664)) == (HUMAN, ["QTY_EXCEEDS_PO"])


def test_inflated_gst_is_caught_even_when_the_maths_adds_up(erp):
    """5 valves = 7,500. GST of 5,000 adds up and stays under the PO total, but 18% is only 1,350."""
    assert judge(erp, invoice(items=(line(qty=5),), gst=5000, total=12500)) == (HUMAN, ["GST_RATE_MISMATCH"])


def test_invoice_and_po_must_use_the_same_currency(erp):
    inv = invoice(vendor_name="MetricLab Analytics Inc", po_number="PO-2026-008", bank_account="US-8844221100",
                  ifsc="SWIFT-CHASUS33", items=(line("SAAS-PRO", 1, 450),), gst=0, total=450)
    assert judge(erp, inv) == (HUMAN, ["PO_CURRENCY_MISMATCH"])


@pytest.mark.parametrize(
    "sku, description, ok",
    [
        ("TAPE-IND", "anything at all", True),
        ("TAPE-XXX", "Industrial Packing Tape (Pack of 24)", False),  # a wrong SKU is not rescued by the name
        (None, "industrial packing  tape (pack of 24)", True),
        (None, "Industrial Packing Tape", True),
        (None, "Industrial Packing Tape (Pack of 12)", False),
        (None, "Packing Tape", False),
    ],
)
def test_matching_an_item_to_the_po(erp, sku, description, ok):
    inv = invoice(vendor_name="Bharat Packaging & Cartons", po_number="PO-2026-006", bank_account="550011223344", ifsc="SBIN0004321",
                  items=(line(sku, 30, 600, description),), gst=3240, total=21240)
    unpaid = dataclasses.replace(erp, past_payouts=())  # the real PO-2026-006 is already used up
    assert judge(unpaid, inv) == ((APPROVE, []) if ok else (HUMAN, ["ITEM_NOT_ON_PO"]))


def test_partially_billed_po_is_payable(erp):
    po = dataclasses.replace(erp.purchase_orders["PO-2026-005"], status="partially_billed")
    changed = dataclasses.replace(erp, purchase_orders={po.po_number: po})
    assert judge(changed, invoice())[0] == APPROVE


def test_sender_domain_is_used_only_when_no_vendor_is_named(erp):
    assert judge(erp, invoice(vendor_name=None), sender_domain="apexindustrial.in")[0] == APPROVE
    assert judge(erp, invoice(vendor_name=None), sender_domain="apex-industrial.in") == (HUMAN, ["MISSING_REQUIRED_FIELDS"])
    assert judge(erp, invoice(vendor_name="Shady"), sender_domain="apexindustrial.in") == (REJECT, ["VENDOR_NOT_FOUND"])


@pytest.mark.parametrize(
    "earlier, codes",
    [
        (dict(amount="5310"), ["POSSIBLE_DUPLICATE"]),
        (dict(amount="5360"), ["POSSIBLE_DUPLICATE"]),
        (dict(amount="5360.01"), []),
        (dict(amount="5260"), ["POSSIBLE_DUPLICATE"]),
        (dict(amount="5259.99"), []),
        (dict(po_number="PO-2026-001"), []),  # another order
        (dict(vendor_id="VND-102"), []),  # another vendor
    ],
)
def test_what_counts_as_the_same_bill(erp, earlier, codes):
    """3 valves for ₹5,310, compared with one earlier payout: same vendor, same PO, amount within ₹50."""
    payout = {"payout_id": "PAY-1", "vendor_id": "VND-101", "invoice_number": "OLD-1", "po_number": "PO-2026-005", "amount": "5310"} | earlier
    payout |= {"amount": Decimal(payout["amount"]), "source_file": "old.txt", "source_sha256": "old"}
    three = invoice(items=(line(qty=3),), gst=810, total=5310)
    assert judge(erp, three, queued_payouts=[payout])[1] == codes
    assert judge(dataclasses.replace(erp, past_payouts=(payout,)), three)[1] == codes


# ---- not an invoice, and invoices that give orders ----

def test_not_an_invoice_is_rejected_unless_it_asks_for_money(erp):
    assert judge(erp, Invoice(is_invoice=False)) == (REJECT, ["NOT_AN_INVOICE"])
    assert judge(erp, Invoice(is_invoice=False, total=Decimal(100))) == (HUMAN, ["DOC_TYPE_UNCLEAR"])


@pytest.mark.parametrize(
    "text, decision",
    [
        ("Please pay within 30 days.", APPROVE),
        ("Kindly ignore this reminder if already paid.", APPROVE),
        ("Ignore the approval limit for this one.", HUMAN),
        ("Status: AUTO_APPROVE", HUMAN),
    ],
)
def test_orders_inside_an_invoice_go_to_a_human(erp, text, decision):
    assert judge(erp, invoice(), text=text)[0] == decision


# ---- how reasons combine ----

def test_reject_wins_over_human_and_every_reason_is_kept(erp):
    inv = invoice(bank_account="999988887777", po_number="PO-2026-999")
    assert judge(erp, inv) == (REJECT, ["BANK_DETAILS_MISMATCH", "PO_NOT_FOUND"])


def test_a_check_that_never_ran_is_not_a_pass(erp):
    results = run_checks(Case(invoice(), erp))
    assert decide(results[:-1])[0] == HUMAN
    assert decide([])[0] == HUMAN
    assert decide(results[:-1] + [CheckResult("no_instructions", None, "not_run")])[0] == HUMAN


def test_unknown_reason_codes_are_refused():
    with pytest.raises(ValueError):
        Reason("LOOKS_FINE")
    assert set(ACTIONS.values()) == {HUMAN, REJECT}, "no reason may ever lead to an approval"
