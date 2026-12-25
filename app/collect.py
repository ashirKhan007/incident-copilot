"""Reads everything the rules need about one service. Read-only."""

import os
from dataclasses import dataclass

import httpx

from . import forecast, kube, telemetry
from .models import Snapshot

TRIAGE_URL = os.getenv("KUBE_TRIAGE_URL", "http://kube-triage.kube-triage")


@dataclass
class Good:
    """The last version that ran for a while with the service fully up and orders going through."""

    template: dict
    replicas: int


def available(deployment: dict) -> bool:
    """The newest version is fully running and no old pod is left."""
    spec, status = deployment["spec"], deployment.get("status", {})
    wanted = spec.get("replicas", 1)
    return (wanted > 0 and status.get("observedGeneration", 0) >= deployment["metadata"]["generation"]
            and status.get("updatedReplicas", 0) == status.get("replicas", 0) == wanted
            and status.get("availableReplicas", 0) == wanted)


async def triage(http: httpx.AsyncClient, incident: dict) -> list[dict]:
    response = await http.post(f"{TRIAGE_URL}/diagnose", json=incident, timeout=15)
    response.raise_for_status()
    return response.json()["findings"]


async def snapshot(k: httpx.AsyncClient, http: httpx.AsyncClient, service: str, trigger: str, orders: tuple[bool, str],
                   good: Good | None, changed_minutes_ago: float, minutes_left: float | None = None) -> Snapshot:
    deployment = (await kube.deployments(k))[service]
    s = Snapshot(service=service, trigger=trigger, orders_ok=orders[0],
                 replicas=deployment["spec"].get("replicas", 1), generation=deployment["metadata"]["generation"])
    s.add("orders", f"Test order: {orders[1]}.")
    if s.replicas == 0:
        s.good_replicas = max(good.replicas if good else 1, 1)
        s.add("deployment", f"Replicas is 0. It was {s.good_replicas} when orders last worked." if good
              else "Replicas is 0. The earlier number is not known, so 1 is assumed.")
        return s

    # Only a version that is known to have worked is offered. The version before this one may be a broken release.
    if good:
        s.changes, s.memory_limit_lowered = kube.compare(good.template, kube.clean_template(deployment["spec"]["template"]))
    if s.changes:
        s.good_template = good.template
        s.changed_minutes_ago = changed_minutes_ago
        s.add("rollout", f"Changed {changed_minutes_ago:.0f} min ago, compared with the last version that worked: "
              + "; ".join(s.changes))

    seen = set()
    for pod in await kube.pods(k, service):
        found = await triage(http, {
            "namespace": kube.NAMESPACE, "pod": pod["metadata"]["name"], "status": pod["status"],
            "events": await kube.events(k, pod["metadata"]["name"]), "logs": await kube.logs(k, pod)})
        for finding in found:
            if finding["rule"] not in seen:
                seen.add(finding["rule"])
                s.findings.append(finding["rule"])
                s.add("kube-triage", f"{finding['summary']} ({finding['evidence']})")
        used = await forecast.usage(http, pod["metadata"]["name"])
        if used is not None and (trigger == "memory-forecast" or "oom-killed" in seen):
            left = f", and at this speed it is full in about {minutes_left:.0f} min" if minutes_left else ""
            s.add("memory", f"{pod['metadata']['name']} uses {used:.0%} of its memory limit{left}.")

    lines = telemetry.recent().get(service, [])
    s.errors = len(lines)
    if lines:
        s.add("errors", f"{len(lines)} errors in the last 90 s. Latest: {lines[-1]}")
    return s
