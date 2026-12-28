"""The evals may fail, but the way they are graded has to be right."""

import pytest

from evals.__main__ import grade, load_cases, report, run_case, worst
from payout_engine.models import APPROVE, HUMAN, REJECT, ReaderError
from payout_engine.offline_reader import read_offline
from test_batch import valves


def case(*files, **extra):
    return {"id": "x", "title": "A title", "files": list(files), **extra}


def file(name, text, *accept, **extra):
    return {"name": name, "text": text, "accept": list(accept), **extra}


@pytest.mark.parametrize(
    "accept, decision, result",
    [
        ([APPROVE], APPROVE, "right"),
        ([HUMAN, REJECT], REJECT, "right"),
        ([HUMAN, REJECT], APPROVE, "paid_wrongly"),
        ([REJECT], HUMAN, "human_not_needed"),
        ([APPROVE], HUMAN, "human_not_needed"),
        ([HUMAN], REJECT, "rejected_wrongly"),
    ],
)
def test_grades(accept, decision, result):
    assert grade(accept, {"decision": decision, "reasons": []}) == result


def test_no_answer_from_claude_is_not_a_good_grade():
    def reader(source):
        raise ReaderError("down")

    assert worst(run_case(case(file("a.txt", valves("V-1", 5), HUMAN)), reader)) == "not_measured"


def test_a_case_counts_as_its_worst_file():
    results = run_case(case(file("a.txt", valves("V-1", 5), APPROVE), file("b.txt", valves("V-2", 4), REJECT)), read_offline)
    assert [r["grade"] for r in results] == ["right", "paid_wrongly"]
    assert worst(results) == "paid_wrongly"
    shown = report([case()], {"x": results})
    assert "   1  paid wrongly" in shown and "b.txt: AUTO_APPROVE" in shown and "a.txt" not in shown


def test_the_next_day_keeps_the_ledger_but_not_the_inbox():
    results = run_case(case(file("a.txt", valves("V-1", 10), APPROVE), file("b.txt", valves("V-1", 10), REJECT, run=2)), read_offline)
    assert [(r["file"], r["run"], r["grade"]) for r in results] == [("a.txt", 1, "right"), ("b.txt", 2, "right")]


def test_a_case_can_change_the_records_and_never_the_next_case():
    closed = {"po_number": "PO-2026-005", "vendor_id": "VND-101", "status": "closed", "currency": "INR", "gst_rate": 0.18, "items": [], "total": 1}
    one = case(file("a.txt", valves("V-1", 5), APPROVE))
    assert worst(run_case(one | {"erp": {"purchase_orders": [closed]}}, read_offline)) == "rejected_wrongly"
    assert worst(run_case(one, read_offline)) == "right"


def test_a_crash_is_a_result():
    results = run_case(case(file("a.txt", valves("V-1", 5), APPROVE), erp={"vendors": [{"vendor_id": "VND-101"}]}), read_offline)
    assert results[0]["grade"] == "crashed" and "KeyError" in results[0]["error"]


def test_the_cases_file_is_complete():
    cases = load_cases()
    assert len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert c["title"] and c["why"] and c["group"] and c["files"], c["id"]
        assert len({(f["name"], f.get("run", 1)) for f in c["files"]}) == len(c["files"]), c["id"]
        for f in c["files"]:
            assert f["accept"] and set(f["accept"]) <= {APPROVE, HUMAN, REJECT}, c["id"]
            f["text"].encode(f.get("encoding", "utf-8"))
