"""Breaks the running shop on purpose and records what the copilot does.

    kubectl -n copilot port-forward svc/copilot 8090:80 &
    python tests/drill.py bad-image wrong-address

The script knows the right answer. The copilot does not: it only sees the cluster.
"""

import json
import os
import subprocess
import sys
import time

import httpx

COPILOT = os.getenv("COPILOT_URL", "http://localhost:8090")
RESULTS = os.getenv("RESULTS", "results.jsonl")


def kubectl(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(["kubectl", "-n", os.getenv("SHOP_NAMESPACE", "shop"), *args], input=stdin, check=True,
                          capture_output=True, text=True).stdout


def flag(name: str, variant: str) -> None:
    """Flips a fault switch of the OpenTelemetry Demo."""
    config = json.loads(kubectl("get", "configmap", "flagd-config", "-o", "json"))
    flags = json.loads(config["data"]["demo.flagd.json"])
    flags["flags"][name]["defaultVariant"] = variant
    kubectl("patch", "configmap", "flagd-config", "--type=merge", "-p",
            json.dumps({"data": {"demo.flagd.json": json.dumps(flags)}}))
    kubectl("rollout", "restart", "deployment/flagd")
    kubectl("rollout", "status", "deployment/flagd", "--timeout=60s")


def release(service: str, *change: str):
    return lambda: kubectl("set", *change[:1], f"deployment/{service}", *change[1:])


def spec(service: str) -> dict:
    d = json.loads(kubectl("get", "deployment", service, "-o", "json"))["spec"]
    return {"template": d["template"], "replicas": d["replicas"]}


def restore(service: str, before: dict) -> None:
    kubectl("patch", "deployment", service, "--type=json", "-p", json.dumps(
        [{"op": "replace", "path": f"/spec/{key}", "value": value} for key, value in before.items()]))


def patch(service: str, container: dict):
    """Changes the first container of a service, as a bad release would."""
    def run() -> None:
        name = spec(service)["template"]["spec"]["containers"][0]["name"]
        kubectl("patch", "deployment", service, "-p", json.dumps(
            {"spec": {"template": {"spec": {"containers": [{"name": name, **container}]}}}}))
    return run


def harmless_release_then_payment_fails() -> None:
    kubectl("set", "env", "deployment/checkout", "RELEASE_NOTE=2")
    kubectl("rollout", "status", "deployment/checkout", "--timeout=60s")
    flag("paymentFailure", "100%")


# name: (how to break it, service to blame, right fix or None, how to clean up, seconds to wait)
FAULTS = {
    "bad-image": (release("payment", "image", "payment=docker.io/otel/demo:0.0.0-missing"), "payment", "rollback", None, 120),
    "wrong-address": (release("checkout", "env", "PAYMENT_ADDR=payment:9999"), "checkout", "rollback", None, 120),
    "low-memory": (release("recommendation", "resources", "--limits=memory=60Mi"), "recommendation", "rollback", None, 180),
    "scaled-to-zero": (lambda: kubectl("scale", "deployment/payment", "--replicas=0"), "payment", "scale_up", None, 60),
    "memory-leak": (lambda: flag("emailMemoryLeak", "1000x"), "email", "restart",
                    lambda: flag("emailMemoryLeak", "off"), 600),
    # The payment code itself fails. No pre-approved fix can help, so the right answer is to call a person.
    "payment-code-fails": (lambda: flag("paymentFailure", "100%"), None, None,
                           lambda: flag("paymentFailure", "off"), 120),
}

# Written down together with the right answers before any of them was run, and after the rules were finished.
UNSEEN = {
    "missing-settings": (patch("quote", {"envFrom": [{"configMapRef": {"name": "quote-settings"}}]}),
                         "quote", "rollback", None, 120),
    "wrong-quote-address": (release("shipping", "env", "QUOTE_ADDR=http://quote:9999"), "shipping", "rollback", None, 120),
    "bad-command": (patch("currency", {"command": ["/missing"]}), "currency", "rollback", None, 150),
    "wrong-health-check": (patch("payment", {"readinessProbe": {"tcpSocket": {"port": 9999}}}),
                           "payment", "rollback", None, 150),
    "too-big-for-the-node": (release("recommendation", "resources", "--requests=cpu=64"),
                             "recommendation", "rollback", None, 150),
    "wrong-database": (release("product-catalog", "env", "DB_CONNECTION_STRING=postgres://x:x@no-such-db/x"),
                       "product-catalog", "rollback", None, 150),
    "email-stopped": (lambda: kubectl("scale", "deployment/email", "--replicas=0"), "email", "scale_up", None, 60),
    "cart-store-stopped": (lambda: kubectl("scale", "deployment/valkey-cart", "--replicas=0"),
                           "valkey-cart", None, None, 60),
    "cart-code-fails": (lambda: flag("cartFailure", "100%"), None, None, lambda: flag("cartFailure", "off"), 120),
    "catalog-code-fails": (lambda: flag("productCatalogFailure", "on"), None, None,
                           lambda: flag("productCatalogFailure", "off"), 120),
    # A trap: a harmless release, and right after it a failure somewhere else.
    "innocent-release": (harmless_release_then_payment_fails, None, None, lambda: flag("paymentFailure", "off"), 150),
}


def patch_pod(service: str, pod: dict):
    return lambda: kubectl("patch", "deployment", service, "-p", json.dumps({"spec": {"template": {"spec": pod}}}))


def harmless_release_of_the_broken_service() -> None:
    kubectl("set", "env", "deployment/payment", "RELEASE_NOTE=2")
    kubectl("rollout", "status", "deployment/payment", "--timeout=60s")
    flag("paymentFailure", "100%")


# The final exam. Written after the rules and the prompt were finished, and run once on the finished system.
EXAM = {
    "wrong-shipping-address": (release("checkout", "env", "SHIPPING_ADDR=http://shipping:9999"),
                               "checkout", "rollback", None, 120),
    "wrong-cart-store": (release("cart", "env", "--containers=cart", "VALKEY_ADDR=valkey-cart:9999"),
                         "cart", "rollback", None, 150),
    "tiny-memory": (release("currency", "resources", "--limits=memory=6Mi"), "currency", "rollback", None, 150),
    "catalog-stopped": (lambda: kubectl("scale", "deployment/product-catalog", "--replicas=0"),
                        "product-catalog", "scale_up", None, 60),
    "wrong-liveness-check": (patch("shipping", {"livenessProbe": {"tcpSocket": {"port": 9999}, "periodSeconds": 5}}),
                             "shipping", "rollback", None, 180),
    "missing-volume": (patch_pod("payment", {"volumes": [{"name": "tls", "secret": {"secretName": "no-such-secret"}}]}),
                       "payment", "rollback", None, 150),
    "no-such-node": (patch_pod("quote", {"nodeSelector": {"disk": "ssd"}}), "quote", "rollback", None, 150),
    "start-command-exits": (patch("email", {"command": ["sh", "-c", "exit 3"]}), "email", "rollback", None, 150),
    "queue-stopped": (lambda: kubectl("scale", "deployment/kafka", "--replicas=0"), "kafka", None, None, 60),
    # The hardest one: the failing service was just released, but the release has nothing to do with the failure.
    "innocent-release-same-service": (harmless_release_of_the_broken_service, None, None,
                                      lambda: flag("paymentFailure", "off"), 150),
}


def incidents(http: httpx.Client) -> list[dict]:
    return http.get("/incidents").raise_for_status().json()


def wait(check, seconds: float):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if found := check():
                return found
        except httpx.TransportError:
            pass  # The port-forward reconnects.
        time.sleep(1)
    return None


GROUPS = {"known": FAULTS, "new": UNSEEN, "exam": EXAM}


def drill(http: httpx.Client, name: str, code: str, record: bool = False) -> dict:
    """With `record`, nothing is approved. The facts are saved, so different ways to decide can be compared on them."""
    break_it, service, right_fix, clean_up, patience = (FAULTS | UNSEEN | EXAM)[name]
    if not wait(lambda: (status := http.get("/status").json())["orders_ok"]
                and status["good_versions_known"] >= 10
                and all(i["closed"] for i in incidents(http)), 240):
        raise SystemExit("The shop is not healthy before the drill.")
    known, result = len(incidents(http)), {}
    before = {s: spec(s) for s in ([service] if service else ["checkout", "payment"])}
    start = time.time()
    break_it()
    try:
        found = wait(lambda: incidents(http)[known:], patience)
        result = {"fault": name, "expected": [service, right_fix]}
        if not found:
            return {**result, "correct": False, "state": "not detected"}
        incident, proposal = found[0], found[0]["proposal"]
        result |= {"noticed_seconds": round(time.time() - start), "service": incident["service"],
                   "fix": proposal and proposal["fix"], "cause": proposal["cause"] if proposal else incident["note"],
                   "ai_tokens": incident["ai_tokens"]}
        result["correct"] = result["fix"] == right_fix and service in (None, incident["service"])
        if record:
            facts = http.get(f"/incidents/{incident['id']}/facts").raise_for_status().json()
            http.post(f"/incidents/{incident['id']}/reject", data={"code": code})
            # If the copilot looks at an innocent service, every fix there is wrong.
            right = right_fix if service in (None, incident["service"]) else None
            return {"fault": name, "group": next(g for g, t in GROUPS.items() if name in t), "broken": service, "expected": right, "facts": facts}
        if proposal and result["correct"]:
            approved = time.time()
            http.post(f"/incidents/{incident['id']}/approve", data={"code": code})
            done = wait(lambda: next((i for i in incidents(http) if i["id"] == incident["id"] and i["closed"]), None), 180)
            result |= {"state": done["state"] if done else "stuck", "fix_seconds": round(time.time() - approved)}
        else:
            result["state"] = incident["state"]
        result["incidents_opened"] = len(incidents(http)) - known
        return result
    finally:
        if clean_up:
            clean_up()
        if result.get("state") != "fixed":
            for name_, spec_ in before.items():
                restore(name_, spec_)  # A wrong answer must not spoil the next drill.


if __name__ == "__main__":
    options = {a for a in sys.argv[1:] if a.startswith("--")}
    recording = "--record" in options
    chosen = [a for a in sys.argv[1:] if a not in options] or [
        name for group, table in GROUPS.items() if f"--{group}" in options for name in table] or FAULTS
    with httpx.Client(base_url=COPILOT, timeout=20) as client:
        for fault in chosen:
            line = json.dumps(drill(client, fault, os.getenv("APPROVAL_CODE", ""), recording))
            print(line, flush=True)
            with open(RESULTS, "a") as file:
                file.write(line + "\n")
