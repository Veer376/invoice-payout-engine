"""The trusted records. If one of these files is broken, the whole run stops."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .text import company_key


@dataclass(frozen=True)
class Vendor:
    vendor_id: str
    name: str
    status: str
    bank_account: str
    ifsc: str
    email_domain: str


@dataclass(frozen=True)
class PoItem:
    """One thing we ordered. A line on the invoice is compared with this."""

    sku: str
    description: str
    qty: Decimal  # the most we agreed to buy
    unit_price: Decimal  # the most we agreed to pay for one


@dataclass(frozen=True)
class PurchaseOrder:
    """Our order to a vendor. One order may be billed in several parts."""

    po_number: str
    vendor_id: str
    # open, partially_billed or closed. This belongs to the ERP, so we read it and never change it.
    # It doesn't say how much is left on the order: check_po_budget() works that out.
    status: str
    currency: str
    gst_rate: Decimal
    items: tuple[PoItem, ...]
    total: Decimal  # with GST: all bills on this order together may not go above it


@dataclass(frozen=True)
class Erp:
    vendors: tuple[Vendor, ...]
    purchase_orders: dict[str, PurchaseOrder]
    past_payouts: tuple[dict, ...]

    def find_vendor(self, name: str | None, sender_domain: str | None) -> tuple[Vendor | None, str | None]:
        """Find the vendor by the name on the invoice.

        Only when the invoice names nobody (file 05) do we use the sender's email
        domain. A name we don't know never falls back to the domain.
        """
        if name:
            hits, matched_by = [v for v in self.vendors if company_key(v.name) == company_key(name)], "name"
        elif sender_domain:
            hits, matched_by = [v for v in self.vendors if v.email_domain.casefold() == sender_domain.casefold()], "email_domain"
        else:
            return None, None
        return (hits[0], matched_by) if len(hits) == 1 else (None, None)


def load_erp(data_dir: Path) -> Erp:
    def read(name: str) -> list[dict]:
        return json.loads((data_dir / name).read_text(encoding="utf-8"), parse_float=Decimal, parse_int=Decimal)

    vendors = tuple(
        Vendor(v["vendor_id"], v["name"], v["status"], v["bank_account"], v["ifsc"], v["email_domain"])
        for v in read("vendors.json")
    )
    orders = [
        PurchaseOrder(
            po["po_number"], po["vendor_id"], po["status"], po["currency"], Decimal(po["gst_rate"]),
            tuple(PoItem(i["sku"], i["description"], Decimal(i["qty"]), Decimal(i["unit_price"])) for i in po["items"]),
            Decimal(po["total"]),
        )
        for po in read("purchase_orders.json")
    ]
    by_number = {po.po_number: po for po in orders}
    if len(by_number) != len(orders):
        raise ValueError("purchase_orders.json lists the same PO number twice")
    payouts = tuple(read("past_payouts.json"))
    for payout in payouts:
        # These must exist, or duplicates and used-up POs slip through.
        payout["vendor_id"], payout["invoice_number"], payout["payout_id"], payout["po_number"], payout["amount"]
    return Erp(vendors, by_number, payouts)
