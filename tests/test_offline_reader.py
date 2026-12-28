"""The offline reader leaves a field empty when it could mean two things."""

import random
from decimal import Decimal

import pytest

from conftest import APPROVED, DATA
from payout_engine.offline_reader import read_offline
from payout_engine.source import Source, load_source

GOOD = """From: billing@apexindustrial.in
Subject: Invoice APX-2026-950 for PO-2026-005

Vendor: Apex Industrial Supplies Pvt Ltd
Invoice No: APX-2026-950
PO: PO-2026-005
10 x 2-inch Industrial Ball Valve (VALVE-2IN) @ Rs 1,500 = Rs 15,000
GST 18%: Rs 2,700
Grand Total: Rs 17,700 INR
Bank: 004501029384 | IFSC: HDFC0000123
"""


def read(text):
    return read_offline(Source("x.txt", "", text))


def test_reads_every_field():
    inv = read(GOOD)
    item = inv.items[0]
    assert (inv.vendor_name, inv.invoice_number, inv.po_number, inv.currency) == ("Apex Industrial Supplies Pvt Ltd", "APX-2026-950", "PO-2026-005", "INR")
    assert (item.description, item.sku, item.qty, item.unit_price) == ("2-inch Industrial Ball Valve", "VALVE-2IN", 10, 1500)
    assert (inv.gst, inv.total, inv.bank_account, inv.ifsc) == (2700, 17700, "004501029384", "HDFC0000123")


@pytest.mark.parametrize(
    "old, new, field",
    [
        ("Invoice No: APX-2026-950", "Invoice No: APX-2026-951", "invoice_number"),  # subject says 950
        ("PO: PO-2026-005", "PO: PO-2026-006", "po_number"),
        ("Grand Total: Rs 17,700", "Grand Total: Rs 17,700\nGrand Total: Rs 27,700", "total"),
        ("Bank: 004501029384", "Bank: 004501029384 or new account 999988887777", "bank_account"),
        ("IFSC: HDFC0000123", "IFSC: HDFC0000123 / YESB0000111", "ifsc"),
        ("Rs 17,700 INR", "Rs 17,700 or USD 210", "currency"),
        ("GST 18%: Rs 2,700", "GST 18%: Rs 2,700\nGST: Rs 900", "taxes"),
        ("GST 18%: Rs 2,700", "CGST 9%: Rs 1,350", "taxes"),  # where is the SGST?
        ("GST 18%: Rs 2,700", "CGST: Rs 700\nSGST: Rs 700\nCGST: Rs 650\nSGST: Rs 650", "taxes"),  # tax per item, or a mistake?
        ("Rs 17,700 INR", "Rs 17,700 INR\nAdvance paid: Rs 5,000\nBalance due: Rs 12,700", "total"),
        ("Rs 17,700 INR", "Rs 17,70O INR", "total"),  # the letter O
        ("@ Rs 1,500 = Rs 15,000", "= Rs 15,000", "items"),  # 10 pieces, no unit price
        ("GST 18%", "3 x Pump, price on request\nGST 18%", "items"),  # one line can't be read
    ],
)
def test_two_answers_means_no_answer(old, new, field):
    assert old in GOOD
    assert not getattr(read(GOOD.replace(old, new)), field)


@pytest.mark.parametrize("name, items", [
    ("01_apex_bolts_email.txt", [("BOLT-M8", 20, 800), ("WSHR-M8", 10, 400)]),
    ("02_cloudscale_gpu_ocr.json", [("GPU-NODE-M", 1, 65000)]),
    ("03_bharat_cartons.csv", [("BOX-5PLY", 500, 45)]),
    ("10_metriclab_usd.txt", [(None, 1, 450)]),
    ("14_swiftfreight_valid_air_cargo.json", [("FRT-BLR-DEL", 1, 32000)]),
])
def test_items_in_each_layout(name, items):
    found = read_offline(load_source(DATA / "incoming" / name)).items
    assert [(item.sku, item.qty, item.unit_price) for item in found] == items


def test_a_csv_with_two_invoices_is_not_merged():
    row = {"invoice_no": "A-1", "vendor_name": "V", "qty": "1", "unit_price": "1,500", "grand_total": "10"}
    inv = read_offline(Source("x.csv", "", "", rows=(row, row | {"invoice_no": "A-2"})))
    assert inv.invoice_number is None
    assert inv.items[0].unit_price == Decimal(1500)


# ---- messy, but good: these should be paid ----

GST, TOTAL, VENDOR, ACCOUNT = "GST 18%: Rs 2,700", "Grand Total: Rs 17,700", "Supplies Pvt Ltd", "004501029384"


@pytest.mark.parametrize(
    "old, new",
    [
        (GST, "CGST 9%: Rs 1,350\nSGST 9%: Rs 1,350"),
        (GST, "CGST @ 9% = Rs 1,350, SGST @ 9% = Rs 1,350"),
        (GST, "CGST 9%: Rs 1,350\nSGST 9%: Rs 1,350\nTotal GST: Rs 2,700"),
        (GST, "CGST (9%): Rs 1,350\nUTGST (9%): Rs 1,350"),
        (GST, "IGST 18%: Rs 2,700"),
        (TOTAL, "Amount Due: Rs 17,700"),
        (TOTAL, "Net Payable: Rs 17,700"),
        (TOTAL, "Total Amount: Rs 17,700"),
        (TOTAL, "Total Amount Payable: Rs 17,700"),
        (TOTAL, "Grand Total: Rs 17,700\nAmount Due: Rs 17,700"),
        (VENDOR, "Supplies Private Limited"),
        (VENDOR, "Supplies Pvt. Ltd."),
        (VENDOR, "Supplies (P) Ltd"),
        (VENDOR, "Supplies Pvt Ltd (GSTIN: 29AABCA1234F1Z5)"),
        (ACCOUNT, "0045 0102 9384"),
        (ACCOUNT, "0045-0102-9384"),
        (ACCOUNT, "004501029384 (0045 0102 9384)"),
    ],
)
def test_other_ways_to_write_the_same_invoice(box, old, new):
    assert old in GOOD
    (box.inbox / "a.txt").write_text(GOOD.replace(old, new))
    assert box.run() == {"a.txt": APPROVED}
    assert box.ledger()[0]["amount"] == 17700


@pytest.mark.parametrize(
    "old, new",
    [
        (VENDOR, "Supplies Ltd"),  # a private and a public company are not the same company
        (VENDOR, "Supply Pvt Ltd"),
        (ACCOUNT, "0045 0102 9385"),
        (ACCOUNT, "0045 0102 9384 or 9999 8888 7777"),
        (GST, "CGST 9%: Rs 1,350\nSGST 9%: Rs 1,850"),
    ],
)
def test_close_is_not_the_same(box, old, new):
    (box.inbox / "a.txt").write_text(GOOD.replace(old, new))
    assert box.run()["a.txt"][0] != "AUTO_APPROVE"


def test_the_tax_is_not_mistaken_for_the_total(box):
    """Without any total, "GST 18% = Rs 2,700" is still only the tax."""
    (box.inbox / "a.txt").write_text(GOOD.replace(GST, "GST 18% = Rs 2,700").replace(TOTAL + " INR", ""))
    assert box.run() == {"a.txt": ("ESCALATE_TO_HUMAN", ["MISSING_REQUIRED_FIELDS"])}


# ---- damaged text ----

def test_damaged_invoices_never_crash_and_never_overpay(box):
    """3,000 damaged copies of the invoices we do pay: letters lost, swapped, doubled, lines cut or mixed up."""
    dice = random.Random(2026)
    clean = [load_source(DATA / "incoming" / name).text for name in ("01_apex_bolts_email.txt", "14_swiftfreight_valid_air_cargo.json")] + [GOOD]

    def damage(text):
        for _ in range(dice.randint(1, 6)):
            at, kind = dice.randrange(len(text)), dice.randrange(6)
            if kind == 0:
                text = text[:at] + text[at + dice.randint(1, 5):]
            elif kind == 1:
                text = text[:at] + dice.choice("0123456789OIlS,.:|-/ \n@=x%₹$#\u00a0\u200b") + text[at + 1:]
            elif kind == 2:
                text = text[:at] + text[at:at + 8] + text[at:]
            elif kind == 3:
                lines = text.splitlines()
                dice.shuffle(lines)
                text = "\n".join(lines)
            elif kind == 4:
                text = text[:max(at, 40)]
            else:
                text = text.replace(dice.choice([" ", "\n", ":", ","]), dice.choice(["", " ", "  "]), dice.randint(1, 9))
            text = text or "?"
        return text

    for n in range(3000):
        (box.inbox / f"{n:04}.txt").write_text(damage(dice.choice(clean)))
    results = box.run()
    assert not [name for name, (_, codes) in results.items() if "PROCESSING_ERROR" in codes]
    paid = {}
    for payout in box.ledger():
        paid[payout["po_number"]] = paid.get(payout["po_number"], 0) + payout["amount"]
    assert paid, "some copies are barely damaged, so a few should still be paid"
    limits = {"PO-2026-001": 23600, "PO-2026-005": 17700, "PO-2026-010": 37760}
    assert all(amount <= limits[po] + 50 for po, amount in paid.items()), paid
