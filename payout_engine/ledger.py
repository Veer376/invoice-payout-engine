"""The payout ledger: the list of payments that are approved and waiting to be made.

This program decides, it does not move money. Each AUTO_APPROVE invoice gets one line
here, and a bank or ERP system would pick the lines up and pay them. Files that go to a
human or are rejected never get a line. Running again never adds the same invoice twice.
"""

from __future__ import annotations

import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path

from .erp import Vendor
from .models import Invoice
from .text import id_key


class LedgerError(Exception):
    """The ledger can't be trusted. Stop, because an empty ledger would pay everything again."""


def to_json(data: object) -> str:
    def plain(value: object) -> int | float:
        if isinstance(value, Decimal):
            return int(value) if value == value.to_integral_value() else float(value)
        raise TypeError(f"Cannot save {type(value).__name__}")

    return json.dumps(data, indent=2, ensure_ascii=False, default=plain) + "\n"


def write_atomically(path: Path, text: str) -> None:
    """Write next to the file, then swap. A crash leaves the old file or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def payment_key(vendor_id: str, invoice_number: str) -> str:
    """One name per real-world invoice, so BP-2026-0519 and bp 2026 0519 can't both be paid."""
    return f"{vendor_id}:{id_key(invoice_number)}"


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.payouts: list[dict] = []
        if path.exists():
            try:
                self.payouts = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
                self._check()
            except (ValueError, TypeError, KeyError) as error:
                raise LedgerError(f"{path} is damaged ({error!r}). Restore it from a backup before running again.") from error
        self._keys = {payout["payment_key"] for payout in self.payouts}

    def _check(self) -> None:
        if not isinstance(self.payouts, list):
            raise ValueError("not a list of payouts")
        for payout in self.payouts:
            payout["payout_id"], payout["po_number"], payout["source_file"], payout["source_sha256"]  # the checks need these
            if not payout["amount"] > 0:
                raise ValueError(f"{payout['payout_id']} has no amount")
            if payout["payment_key"] != payment_key(payout["vendor_id"], payout["invoice_number"]):
                raise ValueError(f"{payout['payout_id']} has the wrong payment_key")

    def queue(self, invoice: Invoice, vendor: Vendor, source_file: str, source_sha256: str) -> str:
        """Add one payout and return its id. If this invoice is already there, nothing is added."""
        key = payment_key(vendor.vendor_id, invoice.invoice_number)
        payout_id = f"PAY-{key.replace(':', '-')}"
        if key in self._keys:
            return payout_id
        payout = {
            "payout_id": payout_id,
            "payment_key": key,
            "vendor_id": vendor.vendor_id,
            "invoice_number": invoice.invoice_number,
            "po_number": invoice.po_number.upper(),
            "amount": invoice.total,
            "currency": invoice.currency,
            # Always our own record, never the account written on the invoice.
            "bank_account": vendor.bank_account,
            "ifsc": vendor.ifsc,
            # Approved and waiting, but not paid yet. Nothing in this project changes it:
            # the system that really sends the money would set it to PAID.
            "status": "QUEUED",
            "source_file": source_file,
            "source_sha256": source_sha256,
        }
        # Save to disk first, then remember it. If saving fails, we don't think it is queued.
        write_atomically(self.path, to_json([*self.payouts, payout]))
        self.payouts.append(payout)
        self._keys.add(key)
        return payout_id
