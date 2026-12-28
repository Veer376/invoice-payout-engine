"""The ledger pays once, and refuses to work when it can't be trusted."""

import json
import os

import pytest

from conftest import DATA, invoice
from payout_engine import ledger as ledger_module
from payout_engine.ledger import Ledger, LedgerError
from payout_engine.pipeline import run_batch


def test_the_same_invoice_is_written_once(tmp_path, erp):
    path, vendor = tmp_path / "ledger.json", erp.vendors[0]
    first = Ledger(path).queue(invoice(invoice_number="APX-2026-901"), vendor, "a.txt", "1")
    reopened = Ledger(path)
    assert reopened.queue(invoice(invoice_number="apx 2026/901"), vendor, "b.txt", "2") == first
    assert reopened.queue(invoice(invoice_number="APX-2026-901"), erp.vendors[1], "c.txt", "3") != first
    assert [payout["source_file"] for payout in json.loads(path.read_text())] == ["a.txt", "c.txt"]


def test_the_payout_never_uses_the_account_on_the_invoice(tmp_path, erp):
    path = tmp_path / "ledger.json"
    Ledger(path).queue(invoice(bank_account="999988887777", ifsc="YESB0000111"), erp.vendors[0], "a.txt", "1")
    payout = json.loads(path.read_text())[0]
    assert (payout["bank_account"], payout["ifsc"]) == (erp.vendors[0].bank_account, erp.vendors[0].ifsc)


@pytest.mark.parametrize("damage", ["", "{", "{}", "null", '[{"payout_id": "PAY-1"}]', '["x"]'])
def test_a_damaged_ledger_stops_the_run(tmp_path, damage):
    """Reading it as empty would pay every invoice a second time."""
    path = tmp_path / "payout_ledger.json"
    path.write_text(damage)
    with pytest.raises(LedgerError):
        run_batch(DATA, tmp_path)
    assert path.read_text() == damage
    assert not (tmp_path / "decisions.json").exists()


@pytest.mark.parametrize("old, new", [
    ('"invoice_number": "APX-2026-901"', '"invoice_number": "APX-2026-902"'),
    ('"amount": 23600', '"amount": 0'),
    ('"amount": 23600', '"amount": "23600"'),
])
def test_an_edited_ledger_line_is_noticed(tmp_path, old, new):
    run_batch(DATA, tmp_path)
    path = tmp_path / "payout_ledger.json"
    assert old in path.read_text()
    path.write_text(path.read_text().replace(old, new))
    with pytest.raises(LedgerError):
        run_batch(DATA, tmp_path)


def test_a_crash_while_saving_keeps_the_old_ledger(tmp_path, erp, monkeypatch):
    path = tmp_path / "ledger.json"
    book = Ledger(path)
    book.queue(invoice(invoice_number="A-1"), erp.vendors[0], "a.txt", "1")
    before = path.read_text()

    def crash(*_):
        raise OSError("disk full")

    monkeypatch.setattr(ledger_module.os, "replace", crash)
    with pytest.raises(OSError):
        book.queue(invoice(invoice_number="A-2"), erp.vendors[0], "b.txt", "2")
    assert path.read_text() == before
    assert len(book.payouts) == 1
    assert os.listdir(tmp_path) == ["ledger.json"]
