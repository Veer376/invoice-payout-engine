"""Run it: python -m payout_engine [--offline]"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from .ledger import LedgerError
from .models import ReaderSetupError
from .offline_reader import read_offline
from .pipeline import Reader, run_batch

ROOT = Path(__file__).resolve().parents[1]


def choose_reader(offline: bool, out_dir: Path) -> Reader:
    """Claude if there is a key, otherwise text patterns. This is decided once, before the run."""
    if offline or not os.environ.get("ANTHROPIC_API_KEY"):
        return read_offline
    from .claude_reader import ClaudeReader  # only needed when Claude is used

    return ClaudeReader(saved=out_dir / "claude_readings.json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="payout_engine", description="Decide which invoices are safe to pay.")
    parser.add_argument("--data", type=Path, default=ROOT / "data", help="folder with the ERP records and incoming/")
    parser.add_argument("--out", type=Path, default=ROOT / "output", help="where decisions.json and payout_ledger.json go")
    parser.add_argument("--offline", action="store_true", help="read with text patterns, even if there is an API key")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")

    try:
        reader = choose_reader(args.offline, args.out)
        print(f"Reader: {getattr(reader, 'model', 'offline, no AI')}\n")
        records = run_batch(args.data, args.out, reader)
    except (LedgerError, ReaderSetupError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1

    for record in records:
        codes = ", ".join(reason["code"] for reason in record["reasons"])
        print(f"{record['decision']:<18} {record['source_file']:<40} {codes}")
    print("\n" + ", ".join(f"{count} {decision}" for decision, count in sorted(Counter(r["decision"] for r in records).items())))
    print(f"Saved in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
