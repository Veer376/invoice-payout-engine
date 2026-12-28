"""The real Claude on the real batch, graded like the offline reader. Run with: pytest -m live"""

import json
import os

import pytest
from dotenv import load_dotenv

from conftest import DATA, ROOT
from payout_engine.claude_reader import ClaudeReader
from payout_engine.pipeline import run_batch

pytestmark = pytest.mark.live
EXPECTED = json.loads((ROOT / "tests" / "expected.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def records(tmp_path_factory):
    load_dotenv(ROOT / ".env")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("no ANTHROPIC_API_KEY")
    out = tmp_path_factory.mktemp("live")  # a new folder, so nothing is reused from an earlier run
    return {r["source_file"]: r for r in run_batch(DATA, out, ClaudeReader(out / "claude_readings.json"))}


@pytest.mark.parametrize("name", EXPECTED)
def test_claude_leads_to_the_right_decision(records, name):
    record = records[name]
    assert record["decision"] == EXPECTED[name]["decision"]
    assert sorted(reason["code"] for reason in record["reasons"]) == sorted(EXPECTED[name]["reason_codes"])
