#!/usr/bin/env bash
# Run llama-bench with the 890M defaults and append one result line per test to a TSV file.
# See docs/plans/pc-implementation-plan.md (Task 3)
#
# Usage: scripts/amd-890m/bench.sh [extra llama-bench args]
#   scripts/amd-890m/bench.sh -lm mmap
#   scripts/amd-890m/bench.sh -d 16384
#
# Environment overrides:
#   MODEL     path to the GGUF file (default: ~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf)
#   BIN       llama-bench binary (default: <repo>/build/bin/llama-bench)
#   RESULTS   TSV file to append to (default: ~/models/bench-results.tsv)
#   TAG       free text stored in the "tag" column, e.g. "power=high"
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MODEL="${MODEL:-$HOME/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf}"
BIN="${BIN:-$ROOT/build/bin/llama-bench}"
RESULTS="${RESULTS:-$HOME/models/bench-results.tsv}"
TAG="${TAG:-}"

if [[ ! -x "$BIN" ]]; then
    echo "error: $BIN not found or not executable, build first or set BIN" >&2
    exit 1
fi
if [[ ! -f "$MODEL" ]]; then
    echo "error: model file $MODEL not found" >&2
    exit 1
fi

if [[ ! -s "$RESULTS" ]]; then
    printf 'date\tkernel\tgit_sha\ttag\targs\ttest\ttokens_per_s\n' > "$RESULTS"
fi

date_s="$(date -Iseconds)"
kernel="$(uname -r)"
sha="$(git -C "$ROOT" rev-parse --short HEAD)"
args="$*"

json="$("$BIN" -m "$MODEL" -ngl 99 -fa on -p 512 -n 128 -o json "$@")"

echo "$json" | python3 -I -c '
import json, sys
date_s, kernel, sha, tag, args, results = sys.argv[1:7]
for r in json.load(sys.stdin):
    n_prompt, n_gen, depth = r.get("n_prompt", 0), r.get("n_gen", 0), r.get("n_depth", 0)
    test = ("pp%d" % n_prompt) if n_prompt else ("tg%d" % n_gen)
    if depth:
        test += "@d%d" % depth
    line = "\t".join([date_s, kernel, sha, tag, args, test, "%.2f" % r["avg_ts"]])
    print(line)
    with open(results, "a") as f:
        f.write(line + "\n")
' "$date_s" "$kernel" "$sha" "$TAG" "$args" "$RESULTS"
