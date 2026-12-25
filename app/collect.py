"""Reads everything the rules need about one service. Read-only."""

import os
from dataclasses import dataclass

import httpx

from . import forecast, kube, telemetry
from .models import Snapshot

# Data stores: watched, but never changed. RBAC enforces the same list.
HANDS_OFF = set(os.getenv("HANDS_OFF", "kafka,valkey-cart,astronomy-db,prometheus,otel-collector").split(","))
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


def others(s: Snapshot, deployments: dict[str, dict]) -> None:
    """The cause may be in another service, so its state is a fact too."""
    for name, d in deployments.items():
        if name != s.service and not available(d):
            s.add("other-service", f"{name} is not fully up ({d.get('status', {}).get('availableReplicas', 0)} of "
                  f"{d['spec'].get('replicas', 1)} pods).")
    for name, lines in telemetry.recent().items():
        if name != s.service:
            s.add("other-service", f"{name} reports {len(lines)} errors. Latest: {lines[-1][:250]}")


async def snapshot(k: httpx.AsyncClient, http: httpx.AsyncClient, service: str, trigger: str, orders: tuple[bool, str],
                   good: Good | None, changed_minutes_ago: float, minutes_left: float | None = None) -> Snapshot:
    deployments = await kube.deployments(k)
    deployment = deployments[service]
    s = Snapshot(service=service, trigger=trigger, orders_ok=orders[0],
                 replicas=deployment["spec"].get("replicas", 1), generation=deployment["metadata"]["generation"], protected=service in HANDS_OFF)
    s.add("orders", f"Test order: {orders[1]}.")
    if s.replicas == 0:
        s.good_replicas = max(good.replicas if good else 1, 1)
        s.add("deployment", f"Replicas is 0. It was {s.good_replicas} when orders last worked." if good
              else "Replicas is 0. The earlier number is not known, so 1 is assumed.")
        others(s, deployments)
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
        if trigger == "not-ready" and not all(c.get("ready") for c in pod["status"].get("containerStatuses") or [{}]):
            for event in list(dict.fromkeys(await kube.events(k, pod["metadata"]["name"])))[-3:]:
                s.add("event", event)
        used = await forecast.usage(http, pod["metadata"]["name"])
        if used is not None and (trigger == "memory-forecast" or "oom-killed" in seen):
            left = f", and at this speed it is full in about {minutes_left:.0f} min" if minutes_left else ""
            s.add("memory", f"{pod['metadata']['name']} uses {used:.0%} of its memory limit{left}.")

    lines = telemetry.recent().get(service, [])
    s.errors = len(lines)
    if lines:
        s.add("errors", f"{len(lines)} errors in the last 90 s. Latest: {lines[-1]}")
    others(s, deployments)
    return s
