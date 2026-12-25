"""Keeps the last errors that the shop's services sent through the OpenTelemetry collector."""

import time
from collections import deque
from dataclasses import dataclass


@dataclass
class Error:
    at: float
    service: str
    text: str
    span: tuple[str, str]
    parent: tuple[str, str]


ERRORS: deque[Error] = deque(maxlen=2000)


def _attributes(items: list[dict] | None) -> dict[str, str]:
    return {a["key"]: str(next(iter(a.get("value", {}).values()), "")) for a in items or []}


def add_traces(payload: dict) -> None:
    for resource in payload.get("resourceSpans", []):
        service = _attributes(resource.get("resource", {}).get("attributes")).get("service.name", "unknown")
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                if span.get("status", {}).get("code") != 2:
                    continue
                messages = [span["status"].get("message", "")]
                messages += [_attributes(e.get("attributes")).get("exception.message", "") for e in span.get("events", [])]
                text = next((m for m in messages if m), "error without a message")
                trace = span.get("traceId", "")
                ERRORS.append(Error(time.time(), service, f"{span.get('name', '')}: {text}"[:500],
                                    (trace, span.get("spanId", "")), (trace, span.get("parentSpanId", ""))))


def _group(errors: list[Error]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for e in errors:
        found.setdefault(e.service, []).append(e.text)
    return found


def recent(seconds: float = 90) -> dict[str, list[str]]:
    """Service name to its error lines, newest last."""
    since = time.time() - seconds
    return _group([e for e in ERRORS if e.at >= since])


def origins(seconds: float = 60) -> dict[str, list[str]]:
    """Only errors that started in the service itself. An error is passed on when a step below it failed too."""
    since = time.time() - seconds
    errors = [e for e in ERRORS if e.at >= since]
    passed_on = {e.parent for e in errors if e.parent[1]}
    return _group([e for e in errors if e.span not in passed_on])
