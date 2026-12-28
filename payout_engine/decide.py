"""Turn the check results into one decision."""

from __future__ import annotations

from .models import APPROVE, HUMAN, PASS, REJECT, CheckResult, Reason
from .rules import CHECKS


def decide(results: list[CheckResult]) -> tuple[str, list[Reason]]:
    """Reject beats human, and human beats approve.

    Approve is the last thing left over: every known check has to be there and has
    to have passed. A check that did not run is never read as "fine".
    """
    reasons = [reason for result in results for reason in result.reasons]
    actions = {reason.action for reason in reasons}
    if REJECT in actions:
        return REJECT, reasons
    passed = {result.check for result in results if result.status == PASS}
    not_passed = [name for name, _, _ in CHECKS if name not in passed]
    if not_passed and not reasons:
        reasons = [Reason("CHECKS_INCOMPLETE", {"not_passed": not_passed})]
    return (HUMAN, reasons) if reasons else (APPROVE, [])
