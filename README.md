# Invoice payout engine

Reads the invoices in `data/incoming/`, checks them against the ERP records, and decides for each one: pay, ask a human, or reject. Claude reads the messy files, and code makes every decision.

## Run

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```bash
uv run python -m payout_engine
```

It works without an API key, using text patterns. To let Claude read the files, copy `.env.example` to `.env` and add your key.

The results are in `output/`. `decisions.json` has every file with its reasons and evidence, and `payout_ledger.json` has only the approved invoices. The 18 files give the same result with and without Claude:

| Approved | Human | Rejected |
|---:|---:|---:|
| 3 (₹87,920) | 7 | 8 |

## Test

```bash
uv run pytest
```

247 tests, no key needed. They cover every rule, running the same batch twice, and failures such as Claude being down.

## Evals

A separate AI agent wrote 80 harder invoices without seeing the code. In the first run with Claude, 64 got the right answer and 11 were approved that shouldn't be. After one fix it's 68 and 6. What's still open is in [evals/README.md](evals/README.md).

## Design

[product-spec.md](product-spec.md) has the plan, where the AI stops and code starts, how the AI-written code was checked, and what I'd fix first.
