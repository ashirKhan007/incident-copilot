"""Found in a drill: the copilot once offered a rollback to the previous release, which was itself broken."""

import httpx
import pytest

from app import engine as engine_module
from app.engine import Engine


def deployment(image: str, generation: int, up: bool = True) -> dict:
    n = int(up)
    return {"payment": {
        "metadata": {"name": "payment", "generation": generation},
        "spec": {"replicas": 1, "template": {"metadata": {}, "spec": {"containers": [{"name": "app", "image": image}]}}},
        "status": {"observedGeneration": generation, "updatedReplicas": n, "replicas": 1, "availableReplicas": n}}}


@pytest.fixture
def run(monkeypatch):
    engine, clock = Engine(httpx.AsyncClient(), httpx.AsyncClient()), [1000.0]
    monkeypatch.setattr(engine_module.time, "time", lambda: clock[0])

    def step(d: dict, seconds: float, calm: bool = True) -> str | None:
        engine._remember_good(d, calm)
        clock[0] += seconds
        engine._remember_good(d, calm)
        good = engine.good.get("payment")
        return good and good.template["spec"]["containers"][0]["image"]

    return step


def test_a_version_is_good_only_after_a_quiet_period(run):
    assert run(deployment("v1", 1), 30) is None
    assert run(deployment("v1", 1), 130) == "v1"
    assert run(deployment("v2", 2), 30) == "v1"
    assert run(deployment("v2", 2), 130) == "v2"


def test_a_broken_version_never_becomes_good(run):
    run(deployment("v1", 1), 130)
    assert run(deployment("broken", 2, up=False), 500) == "v1"
    assert run(deployment("orders-fail", 3), 500, calm=False) == "v1"


def test_a_version_that_comes_back_counts_as_a_new_change(monkeypatch):
    engine, clock = Engine(httpx.AsyncClient(), httpx.AsyncClient()), [0.0]
    monkeypatch.setattr(engine_module.time, "time", lambda: clock[0])
    for clock[0], image in ((0.0, "v1"), (100.0, "v2"), (200.0, "v1"), (300.0, "v1")):
        engine._notice_changes(deployment(image, 1))
    assert engine.versions["payment"][1] == 200.0
