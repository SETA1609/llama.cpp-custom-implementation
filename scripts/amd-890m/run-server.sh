#!/usr/bin/env bash
# Run llama-server with the recommended flags for the Geekom A9 Max (Radeon 890M, Vulkan).
# See docs/plans/amd-890m-vulkan-and-zig-build.md
#
# Usage: MODEL=~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf scripts/amd-890m/run-server.sh [extra llama-server args]
#
# Environment overrides:
#   MODEL     path to the GGUF file (required)
#   BIN       llama-server binary (default: <repo>/build/bin/llama-server)
#   CTX       context size (default: 32768)
#   NGL       layers to offload (default: 99)
#   KV_TYPE   KV cache type for K and V (default: q8_0)
#   HOST      listen address (default: 127.0.0.1)
#   PORT      listen port (default: 8080)
#   MTP       set to 1 to add --spec-type draft-mtp (needs a GGUF with MTP heads)
#   MTP_N     max MTP draft tokens (default: 2)
#   N_CPU_MOE if set, add --n-cpu-moe N (keep experts of the first N layers on CPU)
set -euo pipefail

: "${MODEL:?set MODEL to the path of a .gguf file}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BIN="${BIN:-$ROOT/build/bin/llama-server}"

if [[ ! -x "$BIN" ]]; then
    echo "error: $BIN not found or not executable, build first or set BIN" >&2
    exit 1
fi
if [[ ! -f "$MODEL" ]]; then
    echo "error: model file $MODEL not found" >&2
    exit 1
fi
CTX="${CTX:-32768}"
NGL="${NGL:-99}"
KV_TYPE="${KV_TYPE:-q8_0}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8080}"

args=(
    -m "$MODEL"
    -ngl "$NGL"
    --flash-attn on
    --cache-type-k "$KV_TYPE" --cache-type-v "$KV_TYPE"
    -c "$CTX"
    --jinja
    --host "$HOST" --port "$PORT"
)

if [[ "${MTP:-0}" == "1" ]]; then
    args+=(--spec-type draft-mtp --spec-draft-n-max "${MTP_N:-2}")
fi

if [[ -n "${N_CPU_MOE:-}" ]]; then
    args+=(--n-cpu-moe "$N_CPU_MOE")
fi

exec "$BIN" "${args[@]}" "$@"
