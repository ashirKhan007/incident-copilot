#!/usr/bin/env bash
# Tries every network path that should be open and every one that should be closed. Fails on the first surprise.
# Not every cluster enforces a NetworkPolicy, so this has to be tried and not assumed.
set -euo pipefail
cd "$(dirname "$0")/.."

TRY='
import socket, sys
wanted, wrong = sys.argv[1], 0
for target in sys.argv[2:]:
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=4).close()
        found = "open"
    except OSError:
        found = "closed"
    wrong += found != wanted
    print(f"  {target:32} {found:7}" + ("" if found == wanted else f" SHOULD BE {wanted}"))
sys.exit(wrong > 0)'
failed=0

# Without a model in the cluster, a small web server stands in for it, behind the same NetworkPolicy.
if ! kubectl -n copilot get deployment model >/dev/null 2>&1; then
  trap 'kubectl delete -f deploy/model.yaml --wait=false >/dev/null' EXIT
  sed -e 's/copilot-model:local/incident-copilot:local/' -e 's/memory: 8Gi/memory: 64Mi/g' -e 's/cpu: "1"/cpu: 10m/' -e '/readinessProbe/d' \
    -e 's/^        ports: \[{containerPort: 8000}\]/        command: [python, -m, http.server, "8000"]/' \
    deploy/model.yaml | kubectl apply -f - >/dev/null
  kubectl -n copilot rollout status deployment/model --timeout=60s >/dev/null ||
    { kubectl -n copilot describe pod -l app=model | tail -15; exit 1; }
  sleep 5  # The server starts, and the policy reaches the node.
fi

echo "The copilot reaches what it needs:"
kubectl -n copilot exec deploy/copilot -- python -c "$TRY" open \
  frontend.shop:8080 prometheus.shop:9090 kube-triage.kube-triage:80 kubernetes.default:443 \
  model:8000 || failed=1
echo "and nothing else:"
kubectl -n copilot exec deploy/copilot -- python -c "$TRY" closed \
  valkey-cart.shop:6379 astronomy-db.shop:5432 kafka.shop:9092 1.1.1.1:443 || failed=1

echo "Another pod in the shop cannot open the approval page or ask the model:"
kubectl -n shop delete pod stranger --ignore-not-found >/dev/null
kubectl -n shop run stranger --image=incident-copilot:local --image-pull-policy=Never --restart=Never \
  --command -- sleep 120 >/dev/null
kubectl -n shop wait --for=condition=Ready pod/stranger --timeout=60s >/dev/null
kubectl -n shop exec stranger -- python -c "$TRY" open frontend.shop:8080 || failed=1
kubectl -n shop exec stranger -- python -c "$TRY" closed copilot.copilot:80 model.copilot:8000 || failed=1
kubectl -n shop delete pod stranger --wait=false >/dev/null

echo "The model cannot open a connection to anything:"
# Its image has no Python, so a pod with the same label, and so the same policy, tries it.
kubectl -n copilot run model-probe --labels=app=model --image=incident-copilot:local --image-pull-policy=Never \
  --restart=Never --overrides='{"spec": {"automountServiceAccountToken": false, "securityContext": {"runAsNonRoot": true,
    "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"}}, "containers": [{"name": "model-probe",
    "image": "incident-copilot:local", "imagePullPolicy": "Never", "command": ["sleep", "120"], "securityContext":
    {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}}}]}}' >/dev/null
kubectl -n copilot wait --for=condition=Ready pod/model-probe --timeout=60s >/dev/null
kubectl -n copilot exec model-probe -- python -c "$TRY" closed 1.1.1.1:443 10.96.0.1:443 10.96.0.10:53 || failed=1
kubectl -n copilot delete pod model-probe --wait=false >/dev/null
exit $failed
