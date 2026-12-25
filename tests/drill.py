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


def spec(service: str) -> dict:
    d = json.loads(kubectl("get", "deployment", service, "-o", "json"))["spec"]
    return {"template": d["template"], "replicas": d["replicas"]}


def restore(service: str, before: dict) -> None:
    kubectl("patch", "deployment", service, "--type=json", "-p", json.dumps(
        [{"op": "replace", "path": f"/spec/{key}", "value": value} for key, value in before.items()]))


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


def drill(http: httpx.Client, name: str, code: str) -> dict:
    break_it, service, right_fix, clean_up, patience = FAULTS[name]
    if not wait(lambda: (status := http.get("/status").json())["orders_ok"]
                and status["good_versions_known"] >= 10
                and all(i["closed"] for i in incidents(http)), 240):
        raise SystemExit("The shop is not healthy before the drill.")
    known, before, result = len(incidents(http)), service and spec(service), {}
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
        elif result.get("state") != "fixed":
            restore(service, before)  # A wrong answer must not spoil the next drill.


if __name__ == "__main__":
    with httpx.Client(base_url=COPILOT, timeout=20) as client:
        for fault in sys.argv[1:] or FAULTS:
            line = json.dumps(drill(client, fault, os.environ["APPROVAL_CODE"]))
            print(line, flush=True)
            with open(RESULTS, "a") as file:
                file.write(line + "\n")
