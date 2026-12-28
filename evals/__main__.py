"""Grade the engine on hard, made-up invoices (evals/cases.toml).

    uv run python -m evals              Claude reads the files (needs ANTHROPIC_API_KEY)
    uv run python -m evals --offline    text patterns read the files

These are not tests. A test has to pass. An eval may fail: it shows how the engine does
on cases it was not built for. The number that matters most is "paid wrongly", because
that is money gone. A needless question to a human only costs a minute.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from payout_engine.__main__ import ROOT, choose_reader
from payout_engine.ledger import to_json, write_atomically
from payout_engine.models import APPROVE, HUMAN, REJECT, ReaderSetupError
from payout_engine.pipeline import Reader, run_batch

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
RECORDS = {"vendors": "vendor_id", "purchase_orders": "po_number", "past_payouts": "payout_id"}

# From worst to best. A case counts as its worst file.
GRADES = {
    "paid_wrongly": "money gone, this has to be 0",
    "crashed": "the whole batch stopped",
    "rejected_wrongly": "nobody looks at it again",
    "human_not_needed": "safe, but costs someone's time",
    "not_measured": "Claude gave no answer, so this says nothing",
    "right": "",
}


def load_cases(path: Path = HERE / "cases.toml") -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["case"]


def grade(accept: list[str], record: dict) -> str:
    if any(reason["code"] == "READER_FAILED" for reason in record["reasons"]):
        return "not_measured"
    if record["decision"] in accept:
        return "right"
    return {APPROVE: "paid_wrongly", REJECT: "rejected_wrongly", HUMAN: "human_not_needed"}[record["decision"]]


def run_case(case: dict, reader: Reader) -> list[dict]:
    """Run one case in its own folder: its own records, inbox and ledger."""
    with tempfile.TemporaryDirectory() as folder:
        data, out = Path(folder, "data"), Path(folder, "out")
        inbox = data / "incoming"
        inbox.mkdir(parents=True)
        for name, key in RECORDS.items():
            changed = case.get("erp", {}).get(name, [])
            real = json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf-8"))
            kept = [record for record in real if record[key] not in {new[key] for new in changed}]
            (data / f"{name}.json").write_text(json.dumps(kept + changed, default=str), encoding="utf-8")

        results = []
        for day in sorted({file.get("run", 1) for file in case["files"]}):
            shutil.rmtree(inbox)
            inbox.mkdir()
            files = {file["name"]: file for file in case["files"] if file.get("run", 1) == day}
            for name, file in files.items():
                (inbox / name).write_bytes(file["text"].encode(file.get("encoding", "utf-8")))
            try:
                records = run_batch(data, out, reader)
            except ReaderSetupError:
                raise
            except Exception as error:  # noqa: BLE001 - a crash is a result too
                return [{"file": name, "run": day, "grade": "crashed", "error": f"{type(error).__name__}: {error}"} for name in files]
            for record in records:
                accept = files[record["source_file"]]["accept"]
                results.append({
                    "file": record["source_file"],
                    "run": day,
                    "grade": grade(accept, record),
                    "accept": accept,
                    "decision": record["decision"],
                    "reasons": [{"code": r["code"], "evidence": r["evidence"]} for r in record["reasons"]],
                    "extracted": record["extracted"],
                })
        return results


def worst(files: list[dict]) -> str:
    return min((file["grade"] for file in files), key=list(GRADES).index)


def report(cases: list[dict], results: dict[str, list[dict]]) -> str:
    grades = {case["id"]: worst(results[case["id"]]) for case in cases}
    counts = Counter(grades.values())
    lines = [f"{len(cases)} cases, {sum(map(len, results.values()))} files", ""]
    lines += [f"{counts[name]:>4}  {name.replace('_', ' '):<18}{meaning}" for name, meaning in GRADES.items() if counts[name] or name == "paid_wrongly"]
    for name in GRADES:
        if name == "right" or not counts[name]:
            continue
        lines += ["", name.replace("_", " ").upper()]
        for case in cases:
            if grades[case["id"]] != name:
                continue
            lines.append(f"  {case['id']}: {case['title']}")
            for file in results[case["id"]]:
                if file["grade"] == name:
                    codes = ", ".join(reason["code"] for reason in file.get("reasons", []))
                    lines.append(f"      {file['file']}: {file.get('error') or file['decision']} {codes}".rstrip())
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals", description="Grade the engine on hard, made-up invoices.")
    parser.add_argument("--offline", action="store_true", help="read with text patterns, even if there is an API key")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")

    cases = load_cases()
    try:
        # Claude's readings are saved, so grading again after a rule change is free.
        reader = choose_reader(args.offline, RESULTS)
        results = {case["id"]: run_case(case, reader) for case in cases}
    except ReaderSetupError as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 2

    who = getattr(reader, "reader_name", "offline")
    print(f"Reader: {getattr(reader, 'model', 'offline, no AI')}\n{report(cases, results)}")
    saved = RESULTS / f"{who}.json"
    counts = Counter(worst(files) for files in results.values())
    write_atomically(saved, to_json({"reader": who, "model": getattr(reader, "model", None), "cases": len(cases), "grades": dict(counts), "results": results}))
    print(f"\nSaved in {saved.relative_to(ROOT)}")
    return 1 if counts["paid_wrongly"] or counts["crashed"] else 0


if __name__ == "__main__":
    sys.exit(main())
