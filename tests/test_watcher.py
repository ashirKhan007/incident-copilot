"""Found in a drill: a memory warning on one service hid the reason why orders failed on another."""

import asyncio

import httpx

from app import collect, kube, shop, telemetry
from app.engine import Engine
from app.models import Incident


def deployment(name: str, image: str) -> dict:
    return {"metadata": {"name": name, "generation": 1},
            "spec": {"replicas": 1, "template": {"metadata": {}, "spec": {"containers": [{"name": "a", "image": image}]}}},
            "status": {"observedGeneration": 1, "updatedReplicas": 1, "replicas": 1, "availableReplicas": 1}}


def test_a_memory_warning_does_not_hide_failing_orders(monkeypatch):
    engine, opened = Engine(httpx.AsyncClient(), httpx.AsyncClient()), []
    old, new = deployment("checkout", "v1"), deployment("checkout", "v2")

    async def fake_deployments(_):
        return {"checkout": new, "email": deployment("email", "v1")}

    async def fake_order(_):
        return False, "checkout returned HTTP 500"

    async def leaking():
        return {"email": 5.0}

    async def fake_open(service, trigger, minutes):
        opened.append((service, trigger))

    monkeypatch.setattr(kube, "deployments", fake_deployments)
    monkeypatch.setattr(shop, "order", fake_order)
    engine._leaking, engine._open, engine.failed_orders = leaking, fake_open, 5
    engine.good["checkout"] = collect.Good(kube.clean_template(old["spec"]["template"]), 1)
    engine.incidents.append(Incident(id=1, service="email", trigger="memory-forecast", state="waiting_approval"))
    telemetry.ERRORS.clear()
    telemetry.add_traces({"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
        "scopeSpans": [{"spans": [{"name": "Charge", "status": {"code": 2}}]}]}]})
    asyncio.run(engine.tick())
    assert ("checkout", "orders-failing") in opened and ("email", "memory-forecast") in opened


def test_blame_goes_to_the_service_where_the_error_started():
    def spans(service: str, *items: dict) -> dict:
        return {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
                "scopeSpans": [{"spans": [{"traceId": "t", "status": {"code": 2}, **i} for i in items]}]}

    telemetry.ERRORS.clear()
    telemetry.add_traces({"resourceSpans": [
        spans("frontend", {"spanId": "1"}),
        spans("checkout", {"spanId": "2", "parentSpanId": "1"}, {"spanId": "3", "parentSpanId": "2"}),
        spans("payment", {"spanId": "4", "parentSpanId": "3"})]})
    assert set(telemetry.recent()) == {"frontend", "checkout", "payment"}
    assert set(telemetry.origins()) == {"payment"}
