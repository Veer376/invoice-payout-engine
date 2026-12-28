"""The whole pipeline on the real batch, graded against tests/expected.json."""

import json
from dataclasses import replace

import pytest

from conftest import APPROVED, DATA, ROOT
from payout_engine.offline_reader import read_offline
from payout_engine.pipeline import run_batch

EXPECTED = json.loads((ROOT / "tests" / "expected.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    records = {record["source_file"]: record for record in run_batch(DATA, out)}
    return records, out


def test_every_file_gets_exactly_one_decision(run):
    assert sorted(run[0]) == sorted(EXPECTED) == sorted(p.name for p in (DATA / "incoming").iterdir() if p.name[0] != ".")


@pytest.mark.parametrize("name", EXPECTED)
def test_decision_and_reasons(run, name):
    record = run[0][name]
    assert record["decision"] == EXPECTED[name]["decision"]
    assert sorted(reason["code"] for reason in record["reasons"]) == sorted(EXPECTED[name]["reason_codes"])


def test_only_approved_invoices_are_in_the_ledger(run):
    records, out = run
    ledger = json.loads((out / "payout_ledger.json").read_text(encoding="utf-8"))
    approved = [name for name, answer in EXPECTED.items() if answer["decision"] == "AUTO_APPROVE"]
    assert [payout["source_file"] for payout in ledger] == approved
    assert [payout["payout_id"] for payout in ledger] == [records[name]["payout_id"] for name in approved]
    assert sum(payout["amount"] for payout in ledger) == 23600 + 26560 + 37760
    assert all(record["payout_id"] is None for name, record in records.items() if name not in approved)


def test_every_decision_can_be_audited(run):
    for name, record in run[0].items():
        assert len(record["checks"]) == 12 and record["source_sha256"] and record["reader"], name
        if record["decision"] != "AUTO_APPROVE":
            assert record["reasons"], name
        for field in ("vendor_name", "invoice_number", "po_number", "total", "bank_account"):
            if record["extracted"][field] is not None:
                assert record["found_on_line"][field] >= 1, (name, field)


# ---- running it again ----

def test_second_run_changes_nothing(tmp_path):
    first = run_batch(DATA, tmp_path)
    files = {name: (tmp_path / name).read_bytes() for name in ("decisions.json", "payout_ledger.json")}
    for _ in range(2):
        assert run_batch(DATA, tmp_path) == first
        assert files == {name: (tmp_path / name).read_bytes() for name in files}


def test_same_file_twice_under_another_name(box):
    box.put("01_apex_bolts_email.txt")
    box.put("01_apex_bolts_email.txt", "copy.txt")
    for _ in range(2):
        assert box.run() == {"01_apex_bolts_email.txt": APPROVED, "copy.txt": ("REJECT", ["DUPLICATE_IN_BATCH"])}
        assert len(box.ledger()) == 1


def test_resent_in_a_later_batch_in_another_format(box):
    box.put("03_bharat_cartons.csv")
    assert box.run()["03_bharat_cartons.csv"] == APPROVED
    (box.inbox / "03_bharat_cartons.csv").unlink()
    box.put("04_bharat_cartons_fwd_email.txt", change=lambda text: text.replace("BP-2026-0519", "bp/2026/0519"))
    assert box.run() == {"04_bharat_cartons_fwd_email.txt": ("REJECT", ["DUPLICATE_ALREADY_PAID"])}
    assert len(box.ledger()) == 1


def test_a_copy_that_sorts_first_does_not_unapprove_the_paid_one(box):
    box.put("03_bharat_cartons.csv")
    box.run()
    box.put("04_bharat_cartons_fwd_email.txt", "00_copy.txt")
    assert box.run() == {"00_copy.txt": ("REJECT", ["DUPLICATE_ALREADY_PAID"]), "03_bharat_cartons.csv": APPROVED}
    assert len(box.ledger()) == 1


def test_a_changed_amount_does_not_make_it_a_new_invoice(box):
    box.put("01_apex_bolts_email.txt")
    box.run()
    box.put("01_apex_bolts_email.txt", change=lambda text: text.replace("23,600", "23,610"))
    assert box.run() == {"01_apex_bolts_email.txt": ("REJECT", ["DUPLICATE_ALREADY_PAID"])}
    assert [payout["amount"] for payout in box.ledger()] == [23600]


def test_second_copy_is_flagged_even_if_the_first_was_not_approved(box):
    box.put("06_swiftfreight_bank_change.txt")
    good = lambda text: text.replace("999988887777", "778899001122").replace("YESB0000111", "UTIB0000789")
    box.put("06_swiftfreight_bank_change.txt", "07_again.txt", good)
    assert box.run()["07_again.txt"] == ("REJECT", ["DUPLICATE_IN_BATCH"])
    assert box.ledger() == []


def test_a_packing_slip_does_not_block_the_real_invoice(box):
    slip = "Vendor: Apex Industrial Supplies Pvt Ltd\nNOT A TAX INVOICE\nGoods for Invoice No: APX-2026-901, PO-2026-001\n"
    (box.inbox / "00_slip.txt").write_text(slip)
    box.put("01_apex_bolts_email.txt")
    assert box.run() == {"00_slip.txt": ("REJECT", ["NOT_AN_INVOICE"]), "01_apex_bolts_email.txt": APPROVED}


def test_the_payout_goes_to_the_account_we_trust(box):
    box.put("01_apex_bolts_email.txt")
    box.run()
    assert (box.ledger()[0]["bank_account"], box.ledger()[0]["ifsc"]) == ("004501029384", "HDFC0000123")


def test_one_file_read_in_two_ways_is_still_paid_once(box):
    """An AI may pick another number out of the same file next time. The file itself was already paid."""
    box.put("01_apex_bolts_email.txt", change=lambda text: text + "Our reference: INV-007\n")
    assert box.run() == {"01_apex_bolts_email.txt": APPROVED}
    second = lambda source: replace(read_offline(source), invoice_number="INV-007")
    assert box.run(reader=second) == {"01_apex_bolts_email.txt": ("REJECT", ["DUPLICATE_ALREADY_PAID"])}
    assert len(box.ledger()) == 1


# ---- one PO is never paid above its total ----

USED_UP = ("ESCALATE_TO_HUMAN", ["PO_OVERBILLED"])
SAME_AGAIN = ("ESCALATE_TO_HUMAN", ["POSSIBLE_DUPLICATE", "PO_OVERBILLED"])


def test_same_bill_with_a_new_invoice_number(box):
    box.put("03_bharat_cartons.csv")
    box.put("04_bharat_cartons_fwd_email.txt", change=lambda text: text.replace("BP-2026-0519", "BP-2026-0520"))
    for _ in range(2):  # the second run must not unapprove the one we paid
        assert box.run() == {"03_bharat_cartons.csv": APPROVED, "04_bharat_cartons_fwd_email.txt": SAME_AGAIN}
        assert [payout["invoice_number"] for payout in box.ledger()] == ["BP-2026-0519"]


def test_payouts_from_before_the_ledger_count_too(box):
    box.put("05_bharat_already_paid.txt", change=lambda text: text.replace("BP-2026-0412", "BP-2026-0413"))
    assert box.run() == {"05_bharat_already_paid.txt": SAME_AGAIN}


def valves(number, qty, extra=0):
    amount = qty * 1500
    gst = amount * 18 // 100
    return f"""Vendor: Apex Industrial Supplies Pvt Ltd
Invoice: {number}
PO: PO-2026-005
{qty} x 2-inch Industrial Ball Valve @ Rs {amount // qty} = Rs {amount}
GST 18%: Rs {gst}
Total: Rs {amount + gst + extra} INR
Bank: 004501029384 | IFSC: HDFC0000123
"""


@pytest.mark.parametrize("extra, second", [(0, APPROVED), (50, APPROVED), (51, USED_UP)])
def test_a_po_can_be_paid_in_parts_up_to_its_total(box, extra, second):
    """6 and 4 of the 10 valves, ₹17,700 in total. The usual ₹50 is shared by all bills on the PO."""
    (box.inbox / "a.txt").write_text(valves("V-1", 6, extra=min(extra, 1)))
    (box.inbox / "b.txt").write_text(valves("V-2", 4, extra=extra - min(extra, 1)))
    assert box.run() == {"a.txt": APPROVED, "b.txt": second}


@pytest.mark.parametrize("order", [(6, 5, 4, 3), (3, 4, 5, 6), (2, 3, 4, 5)])
def test_paid_total_never_passes_the_po_whatever_the_order(box, order):
    for n, qty in enumerate(order):
        (box.inbox / f"{n}.txt").write_text(valves(f"V-{n}", qty))
        box.run()
        assert sum(payout["amount"] for payout in box.ledger()) <= 17700 + 50
    assert len(box.ledger()) >= 2


# ---- a paid bill that comes back under another number ----

LOOKALIKE = ("ESCALATE_TO_HUMAN", ["POSSIBLE_DUPLICATE"])


@pytest.mark.parametrize(
    "number",
    ["V-0501-R1", "V-501", "V-O5O1", "V-0502"],  # revised, lost a zero, scanned badly, simply the next one
)
def test_the_same_bill_with_a_slightly_different_number(box, number):
    """5 of the 10 valves, so the PO still has room for a second bill like this."""
    (box.inbox / "a.txt").write_text(valves("V-0501", 5))
    (box.inbox / "b.txt").write_text(valves(number, 5))
    for _ in range(2):  # the second run must not unapprove the one we paid
        assert box.run() == {"a.txt": APPROVED, "b.txt": LOOKALIKE}
        assert len(box.ledger()) == 1


def test_it_is_still_noticed_the_next_day(box):
    (box.inbox / "a.txt").write_text(valves("V-0501", 5))
    box.run()
    (box.inbox / "a.txt").rename(box.inbox / "b.txt")
    (box.inbox / "b.txt").write_text(valves("V-0501-R1", 5))
    assert box.run() == {"b.txt": LOOKALIKE}


def test_a_corrected_bill_is_paid_if_the_first_one_was_not(box):
    """Only payouts count. A first copy that went to a human must not block the right one."""
    (box.inbox / "a.txt").write_text(valves("V-0501", 5).replace("004501029384", "999988887777"))
    (box.inbox / "b.txt").write_text(valves("V-0501-R1", 5))
    assert box.run() == {"a.txt": ("ESCALATE_TO_HUMAN", ["BANK_DETAILS_MISMATCH"]), "b.txt": APPROVED}


# ---- failing closed ----

@pytest.mark.parametrize(
    "name, content",
    [("a.txt", b""), ("a.txt", b"\xff\xfe\x00broken"), ("a.json", b"{not json"), ("a.json", b'{"raw_text": null}'),
     ("a.json", b"[]"), ("a.csv", b"invoice_no,vendor_name\n"), ("a.csv", b"a,b\n1,2,3\n"), ("a.pdf", b"%PDF-1.7"), ("a", b"hello")],
)
def test_a_broken_file_goes_to_a_human_and_the_rest_goes_on(box, name, content):
    (box.inbox / name).write_bytes(content)
    box.put("01_apex_bolts_email.txt", "b.txt")
    assert box.run() == {name: ("ESCALATE_TO_HUMAN", ["PROCESSING_ERROR"]), "b.txt": APPROVED}


def test_a_crashing_reader_never_pays(box):
    def reader(source):
        raise TimeoutError("no answer")

    box.put("01_apex_bolts_email.txt")
    assert box.run(reader=reader) == {"01_apex_bolts_email.txt": ("ESCALATE_TO_HUMAN", ["PROCESSING_ERROR"])}
    assert box.ledger() == []
