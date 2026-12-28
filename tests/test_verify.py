"""A reader may be wrong, but it must never get away with a value that isn't in the file."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from conftest import DATA
from payout_engine.models import Invoice
from payout_engine.offline_reader import read_offline
from payout_engine.pipeline import run_batch
from payout_engine.source import load_source
from payout_engine.text import amounts_in
from payout_engine.verify import verify


def lying_reader(target, **lies):
    """Reads every file correctly, except that it changes some values in one of them."""

    def reader(source):
        honest = read_offline(source)
        return replace(honest, **lies) if source.name == target else honest

    return reader


@pytest.mark.parametrize(
    "file, lies",
    [
        # Without the verify step, the first two would be paid.
        ("07_apex_math_mismatch.json", dict(total=Decimal(17700))),
        ("06_swiftfreight_bank_change.txt", dict(bank_account="778899001122", ifsc="UTIB0000789")),
        ("15_garbled_ocr_incomplete.json", dict(vendor_name="Apex Industrial Supplies Pvt Ltd", total=Decimal(23600))),
        ("10_metriclab_usd.txt", dict(currency="INR")),
        ("13_unknown_vendor.txt", dict(vendor_name="CloudScale Infra Solutions")),
    ],
)
def test_a_made_up_value_goes_to_a_human(tmp_path, file, lies):
    records = {r["source_file"]: r for r in run_batch(DATA, tmp_path, reader=lying_reader(file, **lies))}
    record = records[file]
    assert record["decision"] == "ESCALATE_TO_HUMAN"
    not_found = next(r["evidence"]["not_found"] for r in record["reasons"] if r["code"] == "VALUE_NOT_IN_SOURCE")
    assert set(not_found) == set(lies)
    assert file not in [payout["source_file"] for payout in json.loads((tmp_path / "payout_ledger.json").read_text())]


def test_a_made_up_quantity_goes_to_a_human(tmp_path):
    """File 08 bills 14 valves. Reading it as the 10 we ordered must not work."""
    source = load_source(DATA / "incoming" / "08_apex_qty_overage.txt")
    honest = read_offline(source)
    checked = verify(replace(honest, items=(replace(honest.items[0], qty=Decimal(10)),)), source.text)
    assert checked.not_in_source == {"items[0].qty": "10"}
    assert checked.invoice.items[0].qty is None


def test_a_tax_that_was_added_up_by_the_reader_goes_to_a_human():
    """Readers copy each part and code adds them up. A sum that isn't in the file can't be checked."""
    text = "CGST 9%: Rs 1,350\nSGST 9%: Rs 1,350"
    assert verify(Invoice(taxes=(Decimal(1350), Decimal(1350))), text).invoice.gst == 2700
    checked = verify(Invoice(taxes=(Decimal(2700),)), text)
    assert checked.not_in_source == {"taxes[0]": "2700"} and checked.invoice.taxes == ()


@pytest.mark.parametrize("value, ok", [("PO-2026-001", True), ("po-2026-001", True), ("PO-2026-00", False), ("2026-001", False), ("PO-2026", False)])
def test_part_of_a_number_does_not_count(value, ok):
    source = load_source(DATA / "incoming" / "01_apex_bolts_email.txt")
    checked = verify(replace(read_offline(source), po_number=value), source.text)
    assert (checked.invoice.po_number == value) is ok


@pytest.mark.parametrize(
    "line, amounts",
    [
        ("Total: Rs 26,560 INR", {26560}),
        ("Total: Rs.1,26,560.50/-", {Decimal("126560.50")}),
        ("Rs800 and ₹900 and 14x", {800, 900, 14}),
        ("PO-2026-005 | 24-Dec-2026 | 18% | 5-Ply | M8 | 1TB", set()),
        ("22,70O and 2270O", set()),
    ],
)
def test_which_numbers_count(line, amounts):
    assert amounts_in(line) == {Decimal(amount) for amount in amounts}
