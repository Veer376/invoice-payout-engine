# Evals: 80 invoices the engine had never seen

**Purpose.** The 18 sample files all get the right answer, so they no longer show where the engine breaks. These 80 cases do. They cover fraud, duplicates, bad scans, broken files, text that gives orders to the AI, and good invoices in awkward forms.

**How they were made.** A separate AI agent (a Claude Code subagent) wrote them. It got the brief, the records and the 18 samples, and was told not to open the code or the tests. It wrote down the accepted answers before the first run. The engine was finished before anyone looked at the cases.

**How they run.** Each case goes through the whole engine with its own records and an empty ledger. A case with several files counts as its worst file. Run it from the main folder:

```bash
uv run python -m evals             # Claude, about $1.13 the first time, then free (readings are saved)
uv run python -m evals --offline   # text patterns, free
```

## Results

| Result | Claude, first run | Claude, now | Offline, first run | Offline, now |
|---|---:|---:|---:|---:|
| Right | 64 | **68** | 57 | **61** |
| Approved, but shouldn't be | 11 | **6** | 9 | **4** |
| Rejected, but shouldn't be | 1 | 1 | 2 | 2 |
| Sent to a human, but not needed | 4 | 5 | 12 | 13 |
| Crashed | 0 | 0 | 0 | 0 |
| **Total** | 80 | 80 | 80 | 80 |

All runs are from 28 December 2026, with `claude-opus-5-6`. **The first run is the honest score.** After it, one rule was added with these cases in view, so they aren't new to the engine anymore.

"Approved, but shouldn't be" matters most, and it has to be 0. Claude read all 11 of those invoices correctly. What was missing is four rules:

| Missing rule | Cases | Example | Now |
|---|---:|---|---|
| Spot the same bill under a slightly different number | 5 | `BP-2026-0562` comes back as `BP-2026-0562-R1` | Fixed |
| Stop when the text says not to pay | 4 | A PAID stamp, or "we are closing the above account" | Open |
| Count the ₹50,000 limit over the whole PO | 1 | ₹76,700 split into two bills of ₹38,350 | Open |
| Check the sender's address | 1 | `apexindustrlal.in` instead of `apexindustrial.in` | Open |

**The fix.** If a bill has the same vendor, the same PO and the same amount (within ₹50) as an earlier payout, but another invoice number, a human looks at it (`POSSIBLE_DUPLICATE`). The price: two real deliveries for the same amount now wait for a human too. That is the one extra case under "not needed".

**What's open** is explained in part 4 of [product-spec.md](../product-spec.md).

**What held:** all 4 invoices that tried to give the AI orders were stopped. Approved money always goes to the bank account in our records, never to the one on the invoice.

The cases are in [cases.toml](cases.toml), the result for every file is in [results/](results/), and the first run is in [results/first-run/](results/first-run/).
