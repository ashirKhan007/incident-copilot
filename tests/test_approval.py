"""Approval and fixing against a fake Kubernetes API that records every change."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import engine as engine_module
from app import main, shop, telemetry
from app.engine import Engine
from app.models import Incident, Proposal, Snapshot

TEMPLATE = {"metadata": {"labels": {}}, "spec": {"containers": [{"name": "app", "image": "bad"}]}}
OLD = {"metadata": {"labels": {}}, "spec": {"containers": [{"name": "app", "image": "good"}]}}


class FakeCluster:
    def __init__(self):
        self.generation, self.template, self.patches = 5, TEMPLATE, []

    def deployment(self) -> dict:
        return {"metadata": {"name": "payment", "uid": "1", "generation": self.generation},
                "spec": {"replicas": 1, "template": self.template},
                "status": {"observedGeneration": self.generation, "updatedReplicas": 1, "replicas": 1,
                           "availableReplicas": 1}}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method != "PATCH":
            return httpx.Response(200, json={"items": [self.deployment()]})
        guard, change = json.loads(request.content)
        if guard["value"] != self.generation:
            return httpx.Response(422)
        self.patches.append(change)
        self.template, self.generation = change["value"], self.generation + 1
        return httpx.Response(200, json=self.deployment())


@pytest.fixture
def setup(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(engine_module.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(engine_module, "CHECK_SECONDS", 0.2)
    cluster = FakeCluster()
    k = httpx.AsyncClient(transport=httpx.MockTransport(cluster), base_url="http://k")
    engine = Engine(k, httpx.AsyncClient())
    incident = Incident(id=1, service="payment", trigger="not-ready", state="waiting_approval", generation=5,
                        proposal=Proposal(cause="<b>bad</b>", fix="rollback", risk="r", undo="u", evidence=["E1"]))
    engine.incidents.append(incident)
    engine.snapshots[1] = Snapshot(service="payment", trigger="not-ready", orders_ok=False, replicas=1, generation=5,
                                   good_template=OLD)
    return cluster, engine, incident


def orders(monkeypatch, ok: bool) -> None:
    async def order(_):
        return ok, ""

    monkeypatch.setattr(shop, "order", order)


async def approve_and_wait(engine: Engine, incident: Incident) -> str:
    problem = await engine.approve(incident)
    await asyncio.gather(*engine.tasks)
    return problem


def test_fix_that_works(setup, monkeypatch):
    cluster, engine, incident = setup
    orders(monkeypatch, True)
    asyncio.run(approve_and_wait(engine, incident))
    assert incident.state == "fixed"
    assert [p["value"] for p in cluster.patches] == [OLD]


def test_fix_that_does_not_help_is_undone(setup, monkeypatch):
    cluster, engine, incident = setup
    orders(monkeypatch, False)
    asyncio.run(approve_and_wait(engine, incident))
    assert incident.state == "fix_failed"
    assert [p["value"] for p in cluster.patches] == [OLD, TEMPLATE]


def test_nothing_happens_if_the_service_changed_after_the_proposal(setup, monkeypatch):
    cluster, engine, incident = setup
    orders(monkeypatch, True)
    cluster.generation = 6
    asyncio.run(approve_and_wait(engine, incident))
    assert incident.state == "expired" and cluster.patches == []


def test_two_approvals_run_one_fix(setup, monkeypatch):
    cluster, engine, incident = setup
    orders(monkeypatch, True)

    async def twice():
        return await asyncio.gather(approve_and_wait(engine, incident), approve_and_wait(engine, incident))

    problems = asyncio.run(twice())
    assert len(cluster.patches) == 1 and sum(bool(p) for p in problems) == 1


@pytest.fixture
def web(setup):
    main.app.state.engine = setup[1]
    return TestClient(main.app, follow_redirects=False)  # Without "with", the watcher does not start.


def test_approval_needs_the_code(setup, web, monkeypatch):
    monkeypatch.delenv("APPROVAL_CODE", raising=False)
    assert web.post("/incidents/1/approve", data={"code": ""}).status_code in (422, 503)
    assert web.post("/incidents/1/approve", data={"code": "x"}).status_code == 503
    monkeypatch.setenv("APPROVAL_CODE", "right")
    assert web.post("/incidents/1/approve", data={"code": "wrong"}).status_code == 403
    assert setup[2].state == "waiting_approval" and setup[0].patches == []
    assert web.post("/incidents/1/reject", data={"code": "right"}).status_code == 303
    assert setup[2].state == "rejected"


def test_page_escapes_text_from_the_cluster(web):
    page = web.get("/").text
    assert "<b>bad</b>" not in page and "&lt;b&gt;bad" in page


def test_only_failed_spans_are_kept(web):
    telemetry.ERRORS.clear()
    spans = [{"name": "Charge", "status": {"code": 2, "message": "refused"}}, {"name": "ok", "status": {}}]
    web.post("/v1/traces", json={"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
        "scopeSpans": [{"spans": spans}]}]})
    assert telemetry.recent() == {"checkout": ["Charge: refused"]}
