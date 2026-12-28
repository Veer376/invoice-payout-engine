# Product spec: invoice payout engine

## 1. The plan

### Goal
Pay the safe invoices automatically, never pay one twice, and send the doubtful ones to a human.

### Approach
An LLM or the offline extractor pulls the values out of the invoices. Code checks that those values are really in the file, then decides: approve, ask a human, or reject.

### Steps
a. Go through the 18 files and write the expected decision for each one.
b. Build the rules that check the invoices, with tests for each rule.
c. Build the ledger, so an approved invoice goes in only once, even if we run it again.
d. Build the offline extractor, and check that every value it reads is really in the file.
e. Run it on the 18 files and compare with the expected decisions.
f. Add the Claude extractor and run the same 18 files again.
g. Write harder edge cases as evals, see what breaks, and fix the most serious one.


## 2. LLM and deterministic code

- **The LLM (Claude) extracts, code decides.** Claude pulls the data out of the invoices in a structured format. Every decision is made by deterministic code checks.
Why: AI can make mistakes and can sound sure, so it can't be trusted with payouts.

- **Code checks the LLM.** It verifies that every extracted value really exists in the file.
Why: if the AI invents a number that isn't in the file, we catch it before anything is paid.

## 3. How the AI-written code was checked

- **Expected results first.** I wrote decisions for 18 files and checked the results against the recorded decisions.

- **Broken on purpose.** I had Claude Code break the engine in 99 small ways, one at a time, like removing a rule or changing a limit. At first the tests missed a few, so we added tests. Now they catch all 99.

- **Code review.** I read models.py to check which reason leads to which decision, and rules.py to check that every business rule from the brief is there. I also read ledger.py and verify.py.

- **New edge cases.** I had a separate subagent write 80 harder invoices without seeing the code. With Claude, 64 were right and 11 were approved that shouldn't be. The biggest group was a paid bill coming back under a slightly different number. That is fixed and other are open. 

**Bugs caught**
- If the AI "corrects" the wrong total in file 07, every rule passes and it gets paid. So code checks that each value is really in the file.
- If the AI reads another invoice number from the same file on a second run, it was paid twice. Now a paid file stays paid.

## 4. The worst compromise, and what to fix first

The worst compromise is the payout_ledge.json. It only works if one job runs at a time.

In a test with two jobs running at the same moment, both approved the same invoice (files 03 and 04), and one job's payouts were gone from the ledger.

So I'd fix this first, with SQLite.

After that I'd fix what the evals showed. 6 of the 80 invoices still get approved when they shouldn't:

- **The invoice says don't pay, and we don't listen (4 cases).** One had a PAID stamp. Another said "Please hold this payment." All the fields match, so it goes through. I would have Claude extract that sentence into its own field, and if there is one, have the human look at it.
- **The ₹50,000 limit can be split (1 case).** Assume ₹80,000 bill goes to a human. Split it into ₹40,000 and ₹40000, and both get approved. I'd add up all the bills against same PO, and send it to a human in case >=50000.
- **We don't check who sent it (1 case).** The mail came from apexindustrlal.in, but the real one was apexindustrial.in. The money would still go to the real vendor, as we only pay the account in our records. So we should let the human review it.