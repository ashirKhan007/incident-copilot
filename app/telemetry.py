"""Keeps the last errors that the shop's services sent through the OpenTelemetry collector."""

import time
from collections import deque

ERRORS: deque[tuple[float, str, str]] = deque(maxlen=2000)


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
                ERRORS.append((time.time(), service, f"{span.get('name', '')}: {text}"[:500]))


def recent(seconds: float = 90) -> dict[str, list[str]]:
    """Service name to its error lines, newest last."""
    since, found = time.time() - seconds, {}
    for at, service, text in ERRORS:
        if at >= since:
            found.setdefault(service, []).append(text)
    return found
