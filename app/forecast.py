"""Asks Prometheus which containers will run out of memory soon. No AI, only a straight line through recent usage."""

import os

import httpx

URL = os.getenv("PROMETHEUS_URL", "http://prometheus.shop:9090")
STEP = int(os.getenv("FORECAST_STEP_SECONDS", "30"))
MIN_GROWTH = float(os.getenv("FORECAST_MIN_GROWTH", "0.002"))  # Per step, as a share of the limit.
WINDOW = os.getenv("FORECAST_WINDOW", "2m")
AHEAD_SECONDS = int(os.getenv("FORECAST_AHEAD_SECONDS", "900"))
MIN_AGE_SECONDS = int(os.getenv("FORECAST_MIN_AGE_SECONDS", "240"))

# After a restart the kubelet reports the old container for some minutes more, so only the youngest one counts.
_START = 'container_start_time_seconds{container!="POD"}'
_YOUNGEST = f"and on (id) ({_START} == on (pod, container) group_left max by (pod, container) ({_START}))"
USED = f'max by (pod, container) (container_memory_working_set_bytes{{container!="POD"}} {_YOUNGEST})'
LIMIT = 'max by (pod, container) (container_spec_memory_limit_bytes{container!="POD"} > 0)'
SLOPE = f'max by (pod, container) (deriv(container_memory_working_set_bytes{{container!="POD"}}[{WINDOW}]) {_YOUNGEST})'
AGE = f"time() - max by (pod, container) ({_START})"
# Memory often jumps once and then stays flat. A leak grows in every part of the window, so all steps must go up.
_USE = 'container_memory_working_set_bytes{container!="POD"}'
STEADY = " and ".join(
    f"(max by (pod, container) (min_over_time({_USE}[{STEP}s] offset {i * STEP}s) {_YOUNGEST}) - "
    f"max by (pod, container) (max_over_time({_USE}[{STEP}s] offset {(i + 1) * STEP}s) {_YOUNGEST}))"
    f" / ({LIMIT}) > {MIN_GROWTH}" for i in range(3))
# A fast leak fills the memory in seconds and then sits just below the limit until it crashes. It has no steady growth to
# see, so a jump of a tenth of the limit that stays above four fifths of it counts too. "0 *" means: full now.
# The start-up must be over before the older of the two readings, so the container has to be older here.
JUMP = f"""0 * (max by (pod, container) (avg_over_time({_USE}[1m]) {_YOUNGEST}) / ({LIMIT}) > 0.8)
  and (max by (pod, container) (avg_over_time({_USE}[1m]) {_YOUNGEST})
    - max by (pod, container) (avg_over_time({_USE}[1m] offset 3m) {_YOUNGEST})) / ({LIMIT}) > 0.1
  and ({AGE}) > {MIN_AGE_SECONDS + 120}"""
# Seconds until the limit, for containers that are past half of it, growing steadily, and past start-up.
QUERY = f"""(({LIMIT}) - ({USED})) / (({SLOPE}) > 0) < {AHEAD_SECONDS}
  and ({USED}) / ({LIMIT}) > 0.5 and ({AGE}) > {MIN_AGE_SECONDS} and {STEADY}
  or ({JUMP})"""


async def _query(http: httpx.AsyncClient, query: str) -> list[dict]:
    response = await http.get(f"{URL}/api/v1/query", params={"query": query}, timeout=10)
    response.raise_for_status()
    return response.json()["data"]["result"]


async def running_out(http: httpx.AsyncClient) -> dict[str, float]:
    """Pod name to the estimated minutes until it reaches its memory limit."""
    return {r["metric"]["pod"]: float(r["value"][1]) / 60 for r in await _query(http, QUERY)}


async def usage(http: httpx.AsyncClient, pod: str) -> float | None:
    """Memory in use as a share of the limit."""
    result = await _query(http, f"max by (pod) (({USED}) / ({LIMIT}))")
    return next((float(r["value"][1]) for r in result if r["metric"].get("pod") == pod), None)
