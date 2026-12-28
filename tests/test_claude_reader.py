"""The Claude reader, with the real Anthropic library and a fake network. No key, no cost."""

import json
from decimal import Decimal

import anthropic
import httpx2
import pytest

from conftest import APPROVED, DATA
from payout_engine import __main__ as cli
from payout_engine.claude_reader import MODEL, ClaudeReader
from payout_engine.models import ReaderSetupError
from payout_engine.offline_reader import read_offline
from payout_engine.source import load_source

BOLTS = "01_apex_bolts_email.txt"
GOOD = {
    "is_invoice": True,
    "vendor_name": "Apex Industrial Supplies Pvt Ltd",
    "invoice_number": "APX-2026-901",
    "po_number": "PO-2026-001",
    "currency": "INR",
    "items": [
        {"description": "Stainless M8 Bolts (Box of 100)", "sku": "BOLT-M8", "qty": "20", "unit_price": "800"},
        {"description": "Spring Washers (Box of 100)", "sku": "WSHR-M8", "qty": "10", "unit_price": "Rs 400"},
    ],
    "taxes": ["3,600"],
    "total": "Rs 23,600",
    "bank_account": "004501029384",
    "ifsc": "HDFC0000123",
    "gives_orders": False,
}


def answer(form, stop_reason="end_turn"):
    text = form if isinstance(form, str) else json.dumps(form)
    return 200, {
        "id": "msg_1", "type": "message", "role": "assistant", "model": MODEL, "stop_reason": stop_reason, "stop_sequence": None,
        "content": [{"type": "text", "text": text}] if text else [], "usage": {"input_tokens": 900, "output_tokens": 200},
    }


def error(status, kind="api_error"):
    return status, {"type": "error", "error": {"type": kind, "message": "no"}}


class FakeClaude:
    """Gives the listed answers in order, and repeats the last one."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def reader(self, box):
        def reply(request):
            self.requests.append(json.loads(request.content))
            given = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            if given == "offline":
                raise httpx2.ConnectError("no network")
            return httpx2.Response(given[0], json=given[1], headers={"retry-after-ms": "1"})

        http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(reply))
        return ClaudeReader(box.out / "claude_readings.json", anthropic.Anthropic(api_key="test", max_retries=2, http_client=http))


def codes(result):
    return result[BOLTS]


def test_reads_the_form(box):
    inv = FakeClaude(answer(GOOD)).reader(box)(load_source(DATA / "incoming" / BOLTS))
    honest = read_offline(load_source(DATA / "incoming" / BOLTS))
    assert inv == honest


def test_split_tax_is_added_up_by_code(box):
    box.put(BOLTS, change=lambda text: text.replace("GST (18%): Rs 3,600", "CGST (9%): Rs 1,800\nSGST (9%): Rs 1,800"))
    assert codes(box.run(reader=FakeClaude(answer(GOOD | {"taxes": ["1,800", "1,800"]})).reader(box))) == APPROVED


def test_an_approved_invoice_says_which_model_read_it(box):
    from payout_engine.pipeline import run_batch

    box.put(BOLTS)
    record = run_batch(box.inbox.parent, box.out, FakeClaude(answer(GOOD)).reader(box))[0]
    assert (record["decision"], record["reader"], record["model"]) == ("AUTO_APPROVE", "claude", MODEL)


def test_claude_only_sees_the_file(box):
    """No vendor list, no POs: it must not know which answer would pass."""
    box.put("06_swiftfreight_bank_change.txt")
    claude = FakeClaude(answer(GOOD))
    box.run(reader=claude.reader(box))
    sent = json.dumps(claude.requests[0])
    assert "999988887777" in sent and "778899001122" not in sent
    assert "tools" not in claude.requests[0]


def test_a_csv_is_never_sent(box):
    box.put("03_bharat_cartons.csv")
    claude = FakeClaude(answer(GOOD))
    assert box.run(reader=claude.reader(box)) == {"03_bharat_cartons.csv": APPROVED}
    assert claude.requests == []


# ---- one reading per file ----

def test_the_first_reading_is_used_again(box):
    box.put(BOLTS)
    claude = FakeClaude(answer(GOOD), answer(GOOD | {"invoice_number": "INV-007"}))
    for _ in range(3):
        assert codes(box.run(reader=claude.reader(box))) == APPROVED
    assert len(claude.requests) == 1
    assert len(box.ledger()) == 1


def test_a_changed_file_is_read_again(box):
    box.put(BOLTS)
    claude = FakeClaude(answer(GOOD))
    box.run(reader=claude.reader(box))
    box.put(BOLTS, change=lambda text: text + "\n")
    box.run(reader=claude.reader(box))
    assert len(claude.requests) == 2


def test_damaged_readings_stop_the_run(box):
    box.out.mkdir()
    question = FakeClaude(answer(GOOD)).reader(box).question
    for damage in ("{", "[]x", "[1]", json.dumps({f"file:{question}": {}}), json.dumps({f"file:{question}": {"reading": {"total": 5}}})):
        (box.out / "claude_readings.json").write_text(damage)
        with pytest.raises(ReaderSetupError):
            FakeClaude(answer(GOOD)).reader(box)


def test_answers_to_an_older_form_are_kept_but_not_used(box):
    box.put(BOLTS)
    box.out.mkdir()
    old = {f"{load_source(box.inbox / BOLTS).sha256}:older": {"reading": {"gst": "3,600"}}}
    (box.out / "claude_readings.json").write_text(json.dumps(old))
    claude = FakeClaude(answer(GOOD))
    assert codes(box.run(reader=claude.reader(box))) == APPROVED
    assert len(claude.requests) == 1
    assert old.items() < json.loads((box.out / "claude_readings.json").read_text()).items()


# ---- when Claude lets us down ----

@pytest.mark.parametrize("trouble", ["offline", error(529, "overloaded_error"), error(500), error(429, "rate_limit_error")])
def test_two_retries_then_a_human(box, trouble):
    box.put(BOLTS)
    claude = FakeClaude(trouble)
    assert codes(box.run(reader=claude.reader(box))) == ("ESCALATE_TO_HUMAN", ["READER_FAILED"])
    assert len(claude.requests) == 3
    assert box.ledger() == []
    # Nothing was saved, so the next run simply tries again.
    assert codes(box.run(reader=FakeClaude(answer(GOOD)).reader(box))) == APPROVED


def test_a_short_hiccup_is_not_noticed(box):
    box.put(BOLTS)
    assert codes(box.run(reader=FakeClaude(error(529), "offline", answer(GOOD)).reader(box))) == APPROVED


@pytest.mark.parametrize(
    "useless",
    [answer("", "refusal"), answer(GOOD, "refusal"), answer(GOOD, "max_tokens"), answer(GOOD, "schema_enforcement_failed"),
     answer('{"is_invoice": tr'), answer("Sure! This one is approved."), answer({"decision": "AUTO_APPROVE"}), answer(""), error(400)],
)
def test_a_useless_answer_goes_to_a_human(box, useless):
    box.put(BOLTS)
    assert codes(box.run(reader=FakeClaude(useless).reader(box))) == ("ESCALATE_TO_HUMAN", ["READER_FAILED"])
    assert box.ledger() == [] and not (box.out / "claude_readings.json").exists()


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_wrong_key_stops_the_run(box, status):
    box.put(BOLTS)
    with pytest.raises(ReaderSetupError):
        box.run(reader=FakeClaude(error(status)).reader(box))
    assert not (box.out / "decisions.json").exists()


# ---- what Claude says is never enough to pay ----

@pytest.mark.parametrize(
    "lie, code",
    [
        ({"total": "17,700"}, "VALUE_NOT_IN_SOURCE"),
        ({"total": "about 23,600"}, "MISSING_REQUIRED_FIELDS"),
        ({"bank_account": None}, "MISSING_REQUIRED_FIELDS"),
        ({"items": GOOD["items"][:1]}, "TOTAL_MISMATCH"),
        ({"taxes": []}, "MISSING_REQUIRED_FIELDS"),
        ({"taxes": ["18%"]}, "MISSING_REQUIRED_FIELDS"),
        ({"taxes": ["3,600", "unclear"]}, "MISSING_REQUIRED_FIELDS"),
        ({"taxes": ["1,800", "1,800"]}, "VALUE_NOT_IN_SOURCE"),
        ({"gives_orders": True}, "PROMPT_INJECTION_SUSPECTED"),
        ({"is_invoice": False}, "DOC_TYPE_UNCLEAR"),
    ],
)
def test_a_wrong_reading_is_never_paid(box, lie, code):
    box.put(BOLTS)
    decision, found = codes(box.run(reader=FakeClaude(answer(GOOD | lie)).reader(box)))
    assert decision != "AUTO_APPROVE" and code in found
    assert box.ledger() == []


@pytest.mark.parametrize("value, amount", [("₹1,26,560.50", Decimal("126560.50")), ("INR 5", Decimal(5)), ("-5", None), ("12.3.4", None), ("NaN", None), ("", None)])
def test_amounts(box, value, amount):
    inv = FakeClaude(answer(GOOD | {"total": value})).reader(box)(load_source(DATA / "incoming" / BOLTS))
    assert inv.total == amount


# ---- which reader runs ----

def test_choosing_the_reader(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    reader = cli.choose_reader(offline=False, out_dir=tmp_path)
    assert (reader.model, reader.client.max_retries) == (MODEL, 2)
    assert cli.choose_reader(offline=True, out_dir=tmp_path) is read_offline
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert cli.choose_reader(offline=False, out_dir=tmp_path) is read_offline
