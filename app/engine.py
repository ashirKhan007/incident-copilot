"""Watches the shop, opens incidents, and runs approved fixes."""

import asyncio
import logging
import os
import time

import httpx

from . import collect, fixes, forecast, kube, rules, shop, telemetry
from .models import Incident, Snapshot, now

log = logging.getLogger("copilot")
TICK = float(os.getenv("TICK_SECONDS", "10"))
STUCK_AFTER = float(os.getenv("STUCK_AFTER_SECONDS", "30"))
GOOD_AFTER = float(os.getenv("GOOD_AFTER_SECONDS", "120"))
APPROVAL_MINUTES = float(os.getenv("APPROVAL_MINUTES", "15"))
CHECK_SECONDS = float(os.getenv("CHECK_SECONDS", "120"))
QUIET_AFTER_CLOSE = float(os.getenv("QUIET_SECONDS", "60"))
OPEN = {"waiting_approval", "needs_human", "fixing"}
# Data stores: this service watches them but never changes them. RBAC enforces the same list.
HANDS_OFF = set(os.getenv("HANDS_OFF", "kafka,valkey-cart,astronomy-db,prometheus,otel-collector").split(","))


class Engine:
    def __init__(self, k: httpx.AsyncClient, http: httpx.AsyncClient):
        self.k, self.http = k, http
        self.incidents: list[Incident] = []
        self.snapshots: dict[int, Snapshot] = {}
        self.good: dict[str, collect.Good] = {}
        self.stuck_since: dict[str, float] = {}
        self.versions: dict[str, tuple[dict, float]] = {}  # The pod template and when it was first seen.
        self.calm_since: dict[str, tuple[int, float]] = {}
        self.leaking: dict[str, int] = {}
        self.closed_at: dict[str, float] = {}
        self.order: tuple[bool, str] = (True, "no order placed yet")
        self.failed_orders = 0
        self.lock = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()

    def find(self, incident_id: int) -> Incident | None:
        return next((i for i in self.incidents if i.id == incident_id), None)

    def _close(self, incident: Incident, state: str, note: str) -> None:
        incident.state, incident.note, incident.closed = state, note, now()
        incident.say(note)
        self.closed_at[incident.service] = time.time()
        log.info("incident %s", incident.model_dump_json())

    async def watch(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # The watcher must survive any single bad read.
                log.exception("tick failed")
            await asyncio.sleep(TICK)

    async def tick(self) -> None:
        self.order = await shop.order(self.http)
        self.failed_orders = 0 if self.order[0] else self.failed_orders + 1
        deployments = await kube.deployments(self.k)
        self._notice_changes(deployments)
        suspects = self._broken(deployments)
        # Errors spread to every caller, so they are used only when nothing more direct is known.
        # A memory forecast does not explain failing orders, so it does not count here.
        explained = suspects or any(i.state in OPEN and i.trigger != "memory-forecast" for i in self.incidents)
        if self.failed_orders >= 3 and not explained:
            suspects = self._by_errors(deployments)
        for service, minutes in (await self._leaking()).items():
            suspects.setdefault(service, ("memory-forecast", minutes))
        self._clear(deployments, suspects)
        for service, (trigger, minutes) in suspects.items():
            await self._open(service, trigger, minutes)
        self._remember_good(deployments, calm=self.order[0] and not suspects)

    def _notice_changes(self, deployments: dict[str, dict]) -> None:
        # Kubernetes reuses an old ReplicaSet when a version comes back, so its age is not the time of the change.
        for name, d in deployments.items():
            template = kube.clean_template(d["spec"]["template"])
            if name not in self.versions or self.versions[name][0] != template:
                self.versions[name] = (template, time.time())

    def _broken(self, deployments: dict[str, dict]) -> dict[str, tuple[str, float | None]]:
        found = {}
        for name, d in deployments.items():
            if collect.available(d):
                self.stuck_since.pop(name, None)
                continue
            since = self.stuck_since.setdefault(name, time.time())
            if d["spec"].get("replicas", 1) == 0:
                found[name] = ("scaled-to-zero", None)
            elif time.time() - since >= STUCK_AFTER:
                found[name] = ("not-ready", None)
        return found

    async def _leaking(self) -> dict[str, float]:
        """Services whose forecast says "full soon" three times in a row. One reading is too jumpy."""
        try:
            running_out = await forecast.running_out(self.http)
        except (httpx.HTTPError, KeyError, ValueError) as error:
            log.warning("no forecast: %s", type(error).__name__)
            return {}
        by_service = {pod.rsplit("-", 2)[0]: minutes for pod, minutes in running_out.items()}
        self.leaking = {s: self.leaking.get(s, 0) + 1 for s in by_service}
        return {s: m for s, m in by_service.items() if self.leaking[s] >= 3}

    def _by_errors(self, deployments: dict[str, dict]) -> dict[str, tuple[str, float | None]]:
        """Services that report errors. If some of them changed since orders last worked, only those."""
        noisy = [s for s in telemetry.recent(60) if s in deployments]
        changed = [s for s in noisy if s in self.good and kube.compare(
            self.good[s].template, kube.clean_template(deployments[s]["spec"]["template"]))[0]]
        if changed:
            return {s: ("orders-failing", None) for s in changed}
        # Without a change there is no fix to offer, so one incident is enough: the service with most errors.
        errors = telemetry.recent(60)
        noisy.sort(key=lambda s: len(errors[s]), reverse=True)
        return {s: ("orders-failing", None) for s in noisy[:1]}

    def _remember_good(self, deployments: dict[str, dict], calm: bool) -> None:
        """A version counts as good only after it ran without trouble for GOOD_AFTER seconds."""
        for name, d in deployments.items():
            if not calm or not collect.available(d):
                self.calm_since.pop(name, None)
                continue
            generation = d["metadata"]["generation"]
            known, since = self.calm_since.get(name, (None, 0.0))
            if known != generation:
                self.calm_since[name] = (generation, time.time())
            elif time.time() - since >= GOOD_AFTER:
                self.good[name] = collect.Good(kube.clean_template(d["spec"]["template"]), d["spec"].get("replicas", 1))

    def _clear(self, deployments: dict[str, dict], suspects: dict) -> None:
        for i in self.incidents:
            if i.state not in ("waiting_approval", "needs_human"):
                continue
            if i.state == "waiting_approval" and (now() - i.opened).total_seconds() > APPROVAL_MINUTES * 60:
                self._close(i, "expired", "Nobody approved in time. Nothing was changed.")
            elif i.trigger != "memory-forecast" and self.order[0] and i.service not in suspects \
                    and collect.available(deployments.get(i.service, {"spec": {"replicas": 0}, "metadata": {}})):
                self._close(i, "cleared", "The problem went away without this service.")

    async def _open(self, service: str, trigger: str, minutes: float | None) -> None:
        if any(i.service == service and i.state in OPEN for i in self.incidents):
            return
        if time.time() - self.closed_at.get(service, 0) < QUIET_AFTER_CLOSE:
            return
        s = await collect.snapshot(self.k, self.http, service, trigger, self.order, self.good.get(service),
                                   (time.time() - self.versions[service][1]) / 60, minutes)
        proposal, why_not = rules.decide(s)
        if proposal and service in HANDS_OFF:
            proposal, why_not = None, "This is a data store. It is never changed automatically."
        incident = Incident(id=len(self.incidents) + 1, service=service, trigger=trigger, evidence=s.evidence,
                            generation=s.generation, proposal=proposal, note=why_not,
                            state="waiting_approval" if proposal else "needs_human")
        incident.say(f"Opened: {trigger}.")
        incident.say(f"Rules propose: {proposal.fix}." if proposal else f"No fix proposed: {why_not}")
        self.incidents.append(incident)
        self.snapshots[incident.id] = s
        log.info("incident %s", incident.model_dump_json())

    async def approve(self, incident: Incident) -> str:
        async with self.lock:  # Two clicks must not run the fix twice.
            if incident.state != "waiting_approval":
                return f"This incident is {incident.state}."
            incident.state = "fixing"
        incident.say("Approved by a person.")
        task = asyncio.create_task(self._fix(incident))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return ""

    def reject(self, incident: Incident) -> str:
        if incident.state != "waiting_approval":
            return f"This incident is {incident.state}."
        self._close(incident, "rejected", "Rejected by a person. Nothing was changed.")
        return ""

    async def _fix(self, incident: Incident) -> None:
        s, fix = self.snapshots[incident.id], incident.proposal.fix
        try:
            before = (await kube.deployments(self.k))[incident.service]
            generation = await fixes.apply(self.k, fix, before, s)
        except fixes.Stale:
            return self._close(incident, "expired", "The service changed after the proposal. Nothing was done.")
        except Exception as error:
            log.exception("fix failed")
            return self._close(incident, "fix_failed", f"The fix could not be applied ({type(error).__name__}).")
        incident.say(f"Applied: {fix}.")
        if await self._check(incident.service, generation):
            return self._close(incident, "fixed", "Checked: the service is up and 3 test orders in a row went through.")
        try:
            undone = await fixes.undo(self.k, fix, before, generation)
        except Exception:
            log.exception("undo failed")
            return self._close(incident, "fix_failed", "The fix did not help and could not be undone. A person is needed now.")
        self._close(incident, "fix_failed", "The fix did not help" + (" and was undone." if undone else ".")
                    + " A person is needed.")

    async def _check(self, service: str, generation: int) -> bool:
        deadline, good = time.time() + CHECK_SECONDS, 0
        while time.time() < deadline:
            await asyncio.sleep(3)
            try:
                d = (await kube.deployments(self.k))[service]
                if d["metadata"]["generation"] != generation:
                    return False
                ok = collect.available(d) and (await shop.order(self.http))[0]
            except (httpx.HTTPError, KeyError):
                ok = False
            good = good + 1 if ok else 0
            if good == 3:
                return True
        return False
