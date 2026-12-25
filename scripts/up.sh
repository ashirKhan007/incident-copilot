#!/usr/bin/env bash
# Builds the whole demo in a local kind cluster. Needs docker, kind, kubectl, helm, git and python3 with PyYAML.
set -euo pipefail
cd "$(dirname "$0")/.."
CLUSTER=${CLUSTER:-copilot}
CHART_VERSION=0.43.1
KUBE_TRIAGE_COMMIT=22be9ed

kind get clusters | grep -qx "$CLUSTER" || kind create cluster --name "$CLUSTER"
kubectl config use-context "kind-$CLUSTER"

[ -d .kube-triage ] || git clone -q https://github.com/ashirKhan007/kube-triage .kube-triage
git -C .kube-triage checkout -q "$KUBE_TRIAGE_COMMIT"
docker build -q -t kube-triage:local .kube-triage
docker build -q -t incident-copilot:local .
kind load docker-image kube-triage:local incident-copilot:local --name "$CLUSTER"

kubectl create namespace shop --dry-run=client -o yaml | kubectl apply -f -
helm template shop opentelemetry-demo --repo https://open-telemetry.github.io/opentelemetry-helm-charts \
  --version "$CHART_VERSION" -n shop -f shop/values.yaml | python3 scripts/pin_helpers.py | kubectl -n shop apply -f -
kubectl -n shop apply -f shop/observability.yaml
kubectl apply -k .kube-triage/deploy/overlays/local
kubectl apply -f deploy/copilot.yaml
kubectl -n copilot get secret copilot >/dev/null 2>&1 ||
  kubectl -n copilot create secret generic copilot --from-literal=approval-code="$(openssl rand -hex 8)"
for namespace in shop kube-triage copilot; do
  kubectl -n "$namespace" wait --for=condition=Available deployment --all --timeout=600s
done
