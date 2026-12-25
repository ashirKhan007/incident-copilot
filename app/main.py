import asyncio
import hmac
import logging
import os
from contextlib import asynccontextmanager
from html import escape

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import kube, telemetry
from .engine import Engine
from .models import Incident

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with kube.client() as k, httpx.AsyncClient() as http:
        app.state.engine = Engine(k, http)
        watcher = asyncio.create_task(app.state.engine.watch())
        yield
        watcher.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/traces")
async def traces(request: Request) -> dict:
    """OTLP over HTTP with JSON. The collector sends only spans with errors."""
    telemetry.add_traces(await request.json())
    return {}


@app.get("/incidents")
async def incidents(request: Request) -> list[Incident]:
    return request.app.state.engine.incidents


@app.get("/status")
async def status(request: Request) -> dict:
    e = request.app.state.engine
    return {"orders_ok": e.order[0], "order": e.order[1], "good_versions_known": len(e.good),
            "ai_tokens": sum(i.ai_tokens for i in e.incidents)}


@app.get("/incidents/{incident_id}/facts")
async def facts(request: Request, incident_id: int) -> dict:
    """What the decision was based on. The pod template stays out because it may hold settings nobody should see."""
    snapshot = request.app.state.engine.snapshots.get(incident_id)
    if snapshot is None:
        raise HTTPException(404)
    return snapshot.model_dump(exclude={"good_template"}) | {"can_roll_back": snapshot.good_template is not None}


def _check_code(code: str) -> None:
    expected = os.getenv("APPROVAL_CODE", "")
    if not expected:
        raise HTTPException(503, "Approvals are off because APPROVAL_CODE is not set.")
    if not hmac.compare_digest(code.encode(), expected.encode()):
        raise HTTPException(403, "Wrong approval code. Nothing was changed.")


@app.post("/incidents/{incident_id}/{answer}")
async def decide(request: Request, incident_id: int, answer: str, code: str = Form()) -> RedirectResponse:
    _check_code(code)
    engine: Engine = request.app.state.engine
    incident = engine.find(incident_id)
    if incident is None or answer not in ("approve", "reject"):
        raise HTTPException(404)
    problem = await engine.approve(incident) if answer == "approve" else engine.reject(incident)
    if problem:
        raise HTTPException(409, problem)
    return RedirectResponse("/", status_code=303)


STYLE = """
:root{color-scheme:light dark;--line:#8884;--soft:#8881}
body{font:16px/1.5 system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem}
article{border:1px solid var(--line);border-radius:10px;padding:1rem 1.25rem;margin:1rem 0}
h1{font-size:1.4rem}h2{font-size:1.1rem;margin:0 0 .25rem}
dt{font-weight:600;margin-top:.6rem}dd{margin:0;overflow-wrap:anywhere}
.state{float:right;background:var(--soft);border-radius:6px;padding:.1rem .5rem;font-size:.85rem}
li{overflow-wrap:anywhere}button,input{font:inherit;padding:.35rem .8rem}form{margin-top:1rem}
"""


def _card(i: Incident) -> str:
    cited = set(i.proposal.evidence) if i.proposal else set()
    facts = "".join(f"<li>{'<b>' if e.id in cited else ''}{e.id} {escape(e.source)}{'</b>' if e.id in cited else ''}: "
                    f"{escape(e.text)}</li>" for e in i.evidence)
    body = f"<p>{escape(i.note)}</p>" if i.note else ""
    if p := i.proposal:
        body += (f"<dl><dt>Cause</dt><dd>{escape(p.cause)} (from {', '.join(p.evidence)})</dd>"
                 f"<dt>Proposed fix (by {p.decided_by})</dt><dd>{p.fix.replace('_', ' ')} {escape(i.service)}</dd>"
                 f"<dt>Risk</dt><dd>{escape(p.risk)}</dd><dt>Way back</dt><dd>{escape(p.undo)}</dd></dl>")
    if i.state == "waiting_approval":
        body += (f"<form method='post'><label>Approval code <input name='code' type='password' required></label> "
                 f"<button formaction='/incidents/{i.id}/approve'>Approve</button> "
                 f"<button formaction='/incidents/{i.id}/reject'>Reject</button></form>")
    steps = "".join(f"<li>{escape(line)}</li>" for line in i.log)
    return (f"<article><span class='state'>{i.state.replace('_', ' ')}</span><h2>#{i.id} {escape(i.service)}</h2>"
            f"{body}<details open><summary>Evidence</summary><ul>{facts}</ul></details>"
            f"<details><summary>Timeline</summary><ul>{steps}</ul></details><small>AI tokens: {i.ai_tokens}</small></article>")


@app.get("/", response_class=HTMLResponse)
async def page(request: Request) -> str:
    e: Engine = request.app.state.engine
    cards = "".join(_card(i) for i in reversed(e.incidents)) or "<p>No incidents.</p>"
    orders = "Customers can order." if e.order[0] else "Customers cannot order."
    return (f"<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            f"<title>Incident copilot</title><style>{STYLE}</style><h1>Incident copilot</h1><p>{orders}</p>{cards}</html>")
