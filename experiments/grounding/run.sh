#!/usr/bin/env sh
# Run the grounding check for both candidate models in throwaway containers from the workhorse
# image. ground.py itself waits while workhorse reports gaming/paused/busy.
# Usage (Git Bash on the desktop): sh experiments/grounding/run.sh
set -e
export MSYS_NO_PATHCONV=1
HERE="$(cd "$(dirname "$0")" && pwd -W 2>/dev/null || pwd)"
IMAGE=ghcr.io/dan-kirberger/workhorse:latest
run() {
  docker run --rm --gpus all --name grounding-check \
    -v workhorse_workhorse-models:/models -v "$HERE":/work \
    --add-host host.docker.internal:host-gateway "$IMAGE" sh -c "$1"
}

# Qwen3-VL works with the image's transformers 4.57.
run "python /work/ground.py Qwen/Qwen3-VL-8B-Instruct"
# Qwen3.5 needs transformers 5 plus Triton kernels (flash-linear-attention), which need a C compiler
# and, under WSL, a libcuda.so symlink (the driver only ships libcuda.so.1). The Hub kernel route is
# off because anonymous requests get rate limited (429). All of this lives in the throwaway container.
run "apt-get update -qq && apt-get install -y -qq --no-install-recommends gcc libc6-dev >/dev/null \
  && pip install -q 'transformers>=5.3,<6' flash-linear-attention && (pip uninstall -y -q kernels || true) \
  && mkdir -p /tmp/cuda && ln -sf \$(ldconfig -p | awk '/libcuda.so.1 /{print \$NF; exit}') /tmp/cuda/libcuda.so \
  && USE_HUB_KERNELS=0 TRITON_LIBCUDA_PATH=/tmp/cuda HF_HUB_OFFLINE=1 python -u /work/ground.py Qwen/Qwen3.5-9B"
