"""One batch, start to finish: read, verify, check, decide, record."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from .decide import decide
from .erp import Erp, load_erp
from .ledger import Ledger, to_json, write_atomically
from .models import APPROVE, HUMAN, Invoice, ReaderError, ReaderSetupError, Reason
from .offline_reader import read_offline
from .rules import Case, run_checks
from .source import Source, load_source
from .verify import verify

Reader = Callable[[Source], Invoice]


def run_batch(data_dir: Path, out_dir: Path, reader: Reader = read_offline) -> list[dict]:
    """Decide on every file in data_dir/incoming and pay each approved invoice at most once.

    Broken trusted records, a damaged ledger or a wrong API key stop the whole run.
    Trouble with one incoming file only sends that file to a human.
    """
    erp = load_erp(data_dir)
    ledger = Ledger(out_dir / "payout_ledger.json")
    seen: dict[tuple[str, str], str] = {}
    files = sorted(p for p in (data_dir / "incoming").iterdir() if p.is_file() and not p.name.startswith("."))

    records = []
    for path in files:
        try:
            record, case = _judge(path, erp, ledger, seen, reader)
        except ReaderSetupError:
            raise
        except Exception as error:  # noqa: BLE001 - whatever went wrong, the answer is "ask a human"
            records.append(_error_record(path, error, reader))
            continue
        if record["decision"] == APPROVE:
            record["payout_id"] = ledger.queue(case.invoice, case.vendor, case.source_file, case.source_sha256)
        # A packing slip may mention an invoice number, but it must not block the real invoice.
        if case.invoice.is_invoice and case.duplicate_key:
            seen.setdefault(case.duplicate_key, path.name)
        records.append(record)

    write_atomically(out_dir / "decisions.json", to_json(records))
    return records


def _judge(path: Path, erp: Erp, ledger: Ledger, seen: dict, reader: Reader) -> tuple[dict, Case]:
    source = load_source(path)
    # A CSV has named columns, so no reader has to interpret it.
    used = read_offline if source.rows is not None else reader
    verified = verify(used(source), source.text)
    case = Case(
        verified.invoice,
        erp,
        text=source.text,
        source_file=source.name,
        source_sha256=source.sha256,
        sender_domain=source.sender_domain,
        not_in_source=verified.not_in_source,
        queued_payouts=ledger.payouts,
        seen_in_batch=seen,
    )
    results = run_checks(case)
    decision, reasons = decide(results)
    return {
        "source_file": source.name,
        "source_sha256": source.sha256,
        "decision": decision,
        "reasons": [_reason(reason) for reason in reasons],
        "payout_id": None,
        "vendor_id": case.vendor.vendor_id if case.vendor else None,
        "vendor_matched_by": case.vendor_matched_by,
        "extracted": asdict(case.invoice),
        "found_on_line": verified.found_on_line,
        "checks": [{"check": r.check, "readme_rule": r.readme_rule, "status": r.status} for r in results],
        **_who_read_it(path, reader),
    }, case


def _reason(reason: Reason) -> dict:
    return {"code": reason.code, "action": reason.action, "evidence": reason.evidence}


def _who_read_it(path: Path, reader: Reader) -> dict:
    if path.suffix.lower() == ".csv":
        return {"reader": "csv", "model": None}
    return {"reader": getattr(reader, "reader_name", "offline"), "model": getattr(reader, "model", None)}


def _error_record(path: Path, error: Exception, reader: Reader) -> dict:
    try:
        sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        sha256 = None
    code = "READER_FAILED" if isinstance(error, ReaderError) else "PROCESSING_ERROR"
    reason = Reason(code, {"error": f"{type(error).__name__}: {error}"})
    return {
        "source_file": path.name,
        "source_sha256": sha256,
        "decision": HUMAN,
        "reasons": [_reason(reason)],
        "payout_id": None,
        "vendor_id": None,
        "vendor_matched_by": None,
        "extracted": None,
        "found_on_line": {},
        "checks": [],
        **_who_read_it(path, reader),
    }
