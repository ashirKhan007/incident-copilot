"""Talks to the Kubernetes API. The only writes are the ones in fixes.py."""

import os
import re
import ssl
from pathlib import Path

import httpx

ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
NAMESPACE = os.getenv("SHOP_NAMESPACE", "shop")
SECRET_NAME = re.compile(r"PASS|SECRET|TOKEN|(?<!VAL)KEY|CREDENTIAL|CONNECTION", re.IGNORECASE)
NAME_LABEL = "app.kubernetes.io/component"


def client() -> httpx.AsyncClient:
    if url := os.getenv("KUBE_URL"):  # for example "kubectl proxy"
        return httpx.AsyncClient(base_url=url, timeout=10)
    host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT"]

    def add_token(request: httpx.Request) -> None:
        # Read every time because Kubernetes rotates it.
        request.headers["Authorization"] = f"Bearer {(ACCOUNT / 'token').read_text().strip()}"

    async def hook(request: httpx.Request) -> None:
        add_token(request)

    return httpx.AsyncClient(base_url=f"https://{host}:{port}", timeout=10, event_hooks={"request": [hook]},
                             verify=ssl.create_default_context(cafile=str(ACCOUNT / "ca.crt")))


async def get(k: httpx.AsyncClient, path: str, **params: str) -> dict:
    response = await k.get(path, params=params)
    response.raise_for_status()
    return response.json()


async def deployments(k: httpx.AsyncClient) -> dict[str, dict]:
    items = (await get(k, f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments"))["items"]
    return {d["metadata"]["name"]: d for d in items}


async def pods(k: httpx.AsyncClient, service: str) -> list[dict]:
    return (await get(k, f"/api/v1/namespaces/{NAMESPACE}/pods", labelSelector=f"{NAME_LABEL}={service}"))["items"]


async def events(k: httpx.AsyncClient, pod: str) -> list[str]:
    items = (await get(k, f"/api/v1/namespaces/{NAMESPACE}/events", fieldSelector=f"involvedObject.name={pod}"))["items"]
    return [f"{e.get('reason', '')}: {e.get('message', '')}" for e in items][-50:]


async def logs(k: httpx.AsyncClient, pod: dict) -> str:
    text = []
    for container in pod["status"].get("containerStatuses") or []:
        for previous in ("true", "false"):
            r = await k.get(f"/api/v1/namespaces/{NAMESPACE}/pods/{pod['metadata']['name']}/log",
                            params={"container": container["name"], "previous": previous, "tailLines": 60})
            if r.is_success and r.text:
                text.append(r.text)
                break
    return "\n".join(text)[-20_000:]


def clean_template(template: dict) -> dict:
    """Pod template without the label that Kubernetes adds to each version."""
    labels = {k: v for k, v in template["metadata"].get("labels", {}).items() if k != "pod-template-hash"}
    return {**template, "metadata": {**template["metadata"], "labels": labels}}


def _quantity(text: str | None) -> float:
    if not text:
        return float("inf")
    units = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "k": 1e3, "M": 1e6, "G": 1e9, "m": 1e-3}
    for unit, size in units.items():
        if text.endswith(unit):
            return float(text.removesuffix(unit)) * size
    return float(text)


def compare(old: dict, new: dict) -> tuple[list[str], bool]:
    """What changed between two pod templates, and whether a memory limit went down."""
    changes, lowered = [], False
    before = {c["name"]: c for c in old["spec"]["containers"]}
    for c in new["spec"]["containers"]:
        o = before.pop(c["name"], None)
        if o is None:
            changes.append(f"container {c['name']} added")
            continue
        if o["image"] != c["image"]:
            changes.append(f"image: {o['image']} -> {c['image']}")
        a, b = ({e["name"]: e.get("value", "(reference)") for e in x.get("env", [])} for x in (o, c))
        for name in sorted(a.keys() | b.keys()):
            if a.get(name) != b.get(name):
                shown = "changed (secret, not shown)" if SECRET_NAME.search(name) else f"{a.get(name)} -> {b.get(name)}"
                changes.append(f"env {name}: {shown}")
        if o.get("envFrom") != c.get("envFrom"):
            changes.append(f"envFrom: {o.get('envFrom')} -> {c.get('envFrom')}")
        x, y = ((z.get("resources", {}).get("limits") or {}).get("memory") for z in (o, c))
        if x != y:
            changes.append(f"memory limit: {x} -> {y}")
            lowered |= _quantity(y) < _quantity(x)
        for kind in ("requests", "limits"):
            x, y = (z.get("resources", {}).get(kind) or {} for z in (o, c))
            changes += [f"{key} {kind.removesuffix('s')}: {x.get(key)} -> {y.get(key)}" for key in sorted(x.keys() | y.keys())
                        if x.get(key) != y.get(key) and (kind, key) != ("limits", "memory")]
        rest = [k for k in sorted(o.keys() | c.keys()) if k not in ("image", "env", "envFrom", "resources")
                and o.get(k) != c.get(k)]
        changes += [f"{k} changed" for k in rest]
    changes += [f"container {name} removed" for name in before]
    outside = [k for k in sorted(old["spec"].keys() | new["spec"].keys())
               if k != "containers" and old["spec"].get(k) != new["spec"].get(k)]
    names = {"initContainers": "start-up helper containers"}
    return changes + [f"{names.get(k, k)} changed" for k in outside], lowered
