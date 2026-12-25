"""Decides cause and fix without AI. When the facts do not point to exactly one fix, it decides nothing."""

import re

from .models import Proposal, Snapshot

RECENT_MINUTES = 30
ADDRESS_CHANGE = re.compile(r"env \w*(ADDR|HOST|URL|PORT|ENDPOINT)\w*: ")
CONNECTION_ERROR = re.compile(r"refused|unavailable|no such host|name resolution|timed? ?out|deadline|ECONN|sending request",
                              re.IGNORECASE)
UNDO_ROLLBACK = "Put the current version back."


def decide(s: Snapshot) -> tuple[Proposal | None, str]:
    """Returns a proposal, or None and the reason why the rules cannot decide."""
    if s.protected:
        return None, "This is a data store. It is never changed automatically."

    recent = bool(s.changes) and s.changed_minutes_ago is not None and s.changed_minutes_ago <= RECENT_MINUTES
    can_roll_back = recent and s.good_template is not None

    def rollback(cause: str, *sources: str) -> tuple[Proposal, str]:
        return Proposal(cause=cause, fix="rollback", evidence=s.cite("rollout", *sources), undo=UNDO_ROLLBACK,
                        risk="Everything in the latest release of this service is undone, not only the bad part."), ""

    if s.replicas == 0:
        return Proposal(
            cause="The service was scaled to zero, so nothing answers.", fix="scale_up",
            evidence=s.cite("deployment"), undo="Scale back to zero.",
            risk="If someone stopped it on purpose, it starts again."), ""

    found = set(s.findings)
    broken_release = found & {"image-pull", "missing-config"}
    if broken_release:
        if not can_roll_back:
            return None, "The release is broken, but there is no recent change to go back from."
        what = "an image that cannot be pulled" if "image-pull" in found else "configuration that does not exist"
        return rollback(f"The latest release points to {what}.", "kube-triage")

    out_of_memory = "oom-killed" in found
    if out_of_memory and s.memory_limit_lowered and can_roll_back:
        return rollback("The latest release lowered the memory limit below what the service needs.", "kube-triage")
    if out_of_memory and recent:
        # New code that leaks and a normal leak look the same here.
        return None, "Out of memory right after a release that did not lower the limit. More than one cause fits."
    if out_of_memory or s.trigger == "memory-forecast":
        return Proposal(
            cause="Memory keeps growing until it reaches the limit, which looks like a leak.", fix="restart",
            evidence=s.cite("memory", "kube-triage"), undo="None. A restart cannot be undone.",
            risk="This only buys time. The leak stays until the code is fixed."), ""

    if not s.orders_ok and s.errors and can_roll_back:
        moved = any(ADDRESS_CHANGE.match(change) for change in s.changes)
        cannot_connect = any(CONNECTION_ERROR.search(e.text) for e in s.evidence if e.source == "errors")
        if moved and cannot_connect:
            return rollback("The latest release changed an address, and since then the service cannot connect.", "errors",
                            "orders")
        # A release shortly before the errors may be a coincidence.
        return None, "Errors started after a release, but nothing proves that the release caused them."
    if not s.orders_ok and s.errors:
        return None, "The service reports errors, but nothing was changed recently, so there is no safe fix to offer."
    return None, "No rule matches these facts."
