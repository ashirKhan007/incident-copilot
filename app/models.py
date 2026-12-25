from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

Fix = Literal["rollback", "restart", "scale_up"]
State = Literal["waiting_approval", "needs_human", "fixing", "fixed", "fix_failed", "rejected", "expired", "cleared"]


def now() -> datetime:
    return datetime.now(UTC)


class Evidence(BaseModel):
    """One fact, with the place it was read from."""

    id: str
    source: str
    text: str


class Snapshot(BaseModel):
    """What is known about one service when an incident opens."""

    service: str
    trigger: str
    orders_ok: bool
    replicas: int
    generation: int
    good_replicas: int = 1
    protected: bool = Field(default=False, description="A data store, which is never changed")
    # Pod template to go back to. None when the running version is not newer than the last good one.
    good_template: dict | None = None
    changed_minutes_ago: float | None = None
    changes: list[str] = Field(default_factory=list)
    memory_limit_lowered: bool = False
    findings: list[str] = Field(default_factory=list, description="Rule names from kube-triage")
    errors: int = 0
    evidence: list[Evidence] = Field(default_factory=list)

    def add(self, source: str, text: str) -> None:
        self.evidence.append(Evidence(id=f"E{len(self.evidence) + 1}", source=source, text=text[:500]))

    def cite(self, *sources: str) -> list[str]:
        return [e.id for e in self.evidence if e.source in sources]


class Proposal(BaseModel):
    cause: str
    fix: Fix
    risk: str
    undo: str
    evidence: list[str] = Field(min_length=1)
    decided_by: Literal["rules", "ai"] = "rules"


class Incident(BaseModel):
    id: int
    service: str
    trigger: str
    state: State
    note: str = ""
    opened: datetime = Field(default_factory=now)
    closed: datetime | None = None
    generation: int = 0
    evidence: list[Evidence] = Field(default_factory=list)
    proposal: Proposal | None = None
    ai_tokens: int = 0
    log: list[str] = Field(default_factory=list)

    def say(self, text: str) -> None:
        self.log.append(f"{now():%H:%M:%S} {text}")
