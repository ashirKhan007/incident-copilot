#!/usr/bin/env bash
# Adds a free open model to the cluster: Qwen3.5 (Apache 2.0), run by llama.cpp (MIT) on plain CPUs.
# SIZE=9b (default) needs about 8 GB of free memory. SIZE=4b needs about 4 GB, is faster and makes more mistakes.
# Both downloads are checked against fixed hashes. The model runs without internet access.
set -euo pipefail
cd "$(dirname "$0")/.."
CLUSTER=${CLUSTER:-copilot}
LLAMA=b13710
LLAMA_SHA=6ba5cdcfdaba4168a839c376a87619314eaa0fa2722d8e2653572556d8387c1c
SIZE=${SIZE:-9b}
case $SIZE in
  9b) MODEL_SHA=03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8 MEMORY=8Gi ;;
  4b) MODEL_SHA=00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4 MEMORY=4Gi ;;
  *) echo "SIZE must be 9b or 4b"; exit 1 ;;
esac
BUILD=${BUILD:-.model/$SIZE}

mkdir -p "$BUILD/llama"
cp model/Dockerfile "$BUILD/"
if [ ! -f "$BUILD/llama.tar.gz" ]; then
  curl -fsSL -o "$BUILD/llama.tar.gz" \
    "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA/llama-$LLAMA-bin-ubuntu-x64.tar.gz"
fi
if [ ! -f "$BUILD/model.gguf" ]; then
  token=$(curl -fsS "https://auth.docker.io/token?service=registry.docker.io&scope=repository:ai/qwen3.5:pull" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')
  curl -fsSL -H "Authorization: Bearer $token" -o "$BUILD/model.gguf" \
    "https://registry-1.docker.io/v2/ai/qwen3.5/blobs/sha256:$MODEL_SHA"
fi
echo "$LLAMA_SHA  $BUILD/llama.tar.gz
$MODEL_SHA  $BUILD/model.gguf" | sha256sum -c -
tar -xzf "$BUILD/llama.tar.gz" -C "$BUILD/llama" --strip-components=1

if [ "${1:-}" = "--files-only" ]; then exit; fi
docker build -q -t copilot-model:local "$BUILD"
kind load docker-image copilot-model:local --name "$CLUSTER"
sed "s/memory: 8Gi/memory: $MEMORY/g" deploy/model.yaml | kubectl apply -f -
kubectl -n copilot rollout restart deployment/model
kubectl -n copilot rollout status deployment/model --timeout=300s
kubectl -n copilot set env deployment/copilot AI_BASE_URL=http://model:8000/v1 AI_MODEL="qwen3.5-$SIZE" \
  AI_EXTRA='{"chat_template_kwargs": {"enable_thinking": false}}'
kubectl -n copilot rollout status deployment/copilot --timeout=120s
