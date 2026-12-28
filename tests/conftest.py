import json
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from payout_engine.erp import load_erp
from payout_engine.models import Invoice, LineItem
from payout_engine.pipeline import run_batch

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


@pytest.fixture(scope="session")
def erp():
    return load_erp(DATA)


def line(sku="VALVE-2IN", qty=10, price=1500, description="2-inch Industrial Ball Valve"):
    return LineItem(description, sku, Decimal(str(qty)), Decimal(str(price)))


def invoice(**changes) -> Invoice:
    """A clean invoice for PO-2026-005 (10 valves, ₹17,700). Each test breaks one thing."""
    if "gst" in changes:
        gst = changes.pop("gst")
        changes["taxes"] = () if gst is None else (Decimal(str(gst)),)
    fields = {
        "vendor_name": "Apex Industrial Supplies Pvt Ltd",
        "invoice_number": "APX-1",
        "po_number": "PO-2026-005",
        "currency": "INR",
        "items": (line(),),
        "taxes": (Decimal(2700),),
        "total": Decimal(17700),
        "bank_account": "004501029384",
        "ifsc": "HDFC0000123",
    } | changes
    if fields["total"] is not None:
        fields["total"] = Decimal(str(fields["total"]))
    return Invoice(**fields)


@pytest.fixture
def box(tmp_path):
    """A copy of the ERP records with an empty inbox."""
    for name in ("vendors.json", "purchase_orders.json", "past_payouts.json"):
        (tmp_path / "data" / "incoming").mkdir(parents=True, exist_ok=True)
        shutil.copy(DATA / name, tmp_path / "data" / name)

    class Box:
        inbox, out = tmp_path / "data" / "incoming", tmp_path / "out"

        def put(self, source, name=None, change=lambda text: text):
            text = (DATA / "incoming" / source).read_text(encoding="utf-8")
            (self.inbox / (name or source)).write_text(change(text), encoding="utf-8")

        def run(self, **options):
            return {r["source_file"]: (r["decision"], [x["code"] for x in r["reasons"]]) for r in run_batch(tmp_path / "data", self.out, **options)}

        def ledger(self):
            path = self.out / "payout_ledger.json"
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    return Box()


APPROVED = ("AUTO_APPROVE", [])
