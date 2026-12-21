#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE_NAME="${BENCH_IMAGE:-abra-bench:latest}"
OUT_DIR="${BENCH_OUT_DIR:-$ROOT_DIR/bench/results}"

if [[ -z "${DEEPSEEK_API_KEY:-}" ]]; then
  echo "error: export DEEPSEEK_API_KEY before running $0" >&2
  exit 1
fi

if [[ ! -x "$ROOT_DIR/build/abra_x64" ]]; then
  echo "Building abra_x64..."
  make -C "$ROOT_DIR" cli
fi

mkdir -p "$OUT_DIR"
chmod 777 "$OUT_DIR" 2>/dev/null || true

echo "Building Podman image $IMAGE_NAME..."
podman build -f "$ROOT_DIR/bench/Containerfile" -t "$IMAGE_NAME" "$ROOT_DIR"

echo "Running benchmark suite in Podman..."
podman run --rm \
  -e "DEEPSEEK_API_KEY=$DEEPSEEK_API_KEY" \
  -e "BENCH_SUITE=${BENCH_SUITE:-battle}" \
  -e "BENCH_ONLY=${BENCH_ONLY:-}" \
  -e "BENCH_TIMEOUT_SEC=${BENCH_TIMEOUT_SEC:-300}" \
  -v "$OUT_DIR:/results:Z" \
  "$IMAGE_NAME"

echo "Results written to $OUT_DIR/REPORT.md and $OUT_DIR/results.json"
