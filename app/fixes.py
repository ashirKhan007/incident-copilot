"""The only three changes this service can make. There is no way to run a free-form command."""

import httpx

from .kube import NAMESPACE
from .models import Fix, Snapshot, now

RESTARTED = "copilot/restartedAt"


class Stale(Exception):
    """The service changed after the proposal was made."""


async def _patch(k: httpx.AsyncClient, service: str, generation: int, operations: list[dict]) -> int:
    """Changes a Deployment only if nobody else changed it first. Returns the new generation."""
    guard = {"op": "test", "path": "/metadata/generation", "value": generation}
    response = await k.patch(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{service}",
                             headers={"Content-Type": "application/json-patch+json"}, json=[guard, *operations])
    if response.status_code == 422:
        raise Stale(service)
    response.raise_for_status()
    return response.json()["metadata"]["generation"]


async def apply(k: httpx.AsyncClient, fix: Fix, before: dict, snapshot: Snapshot) -> int:
    """`before` is the Deployment as it is now, `snapshot` is what the person approved."""
    if fix == "rollback":
        operation = {"op": "replace", "path": "/spec/template", "value": snapshot.good_template}
    elif fix == "scale_up":
        operation = {"op": "replace", "path": "/spec/replicas", "value": snapshot.good_replicas}
    else:
        annotations = {**before["spec"]["template"]["metadata"].get("annotations", {}), RESTARTED: now().isoformat()}
        operation = {"op": "add", "path": "/spec/template/metadata/annotations", "value": annotations}
    return await _patch(k, snapshot.service, snapshot.generation, [operation])


async def undo(k: httpx.AsyncClient, fix: Fix, before: dict, generation: int) -> bool:
    """Puts back what the fix replaced. A restart has nothing to put back."""
    if fix == "restart":
        return False
    path = "/spec/template" if fix == "rollback" else "/spec/replicas"
    value = before["spec"]["template"] if fix == "rollback" else before["spec"]["replicas"]
    await _patch(k, before["metadata"]["name"], generation, [{"op": "replace", "path": path, "value": value}])
    return True
