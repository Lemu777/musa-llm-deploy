#!/usr/bin/env bash
# build_musa.sh — compile llama.cpp master with the MUSA backend.
# Run in CARDLESS mode: CPU-only billing, the GPU is not needed to compile.
# Known failure modes (references/PLAN.md F7, lessons L11):
#   - musa_blk.h / successor.h not found -> SDK include-path mismatch, diagnosed below
#   - runtime softmax >48KB smem crash   -> engine-level, NOT fixable at build time
set -uo pipefail
ROOT=/root/autodl-tmp/qwen-deploy
SRC=${LLAMA_SRC:-$ROOT/llama.cpp}
BIN=$SRC/build/bin/llama-server
LOGS=$ROOT/logs; mkdir -p "$LOGS"
exec >>"$LOGS/build.log" 2>&1
if [ -x "$BIN" ]; then echo "[build] already built: $BIN"; exit 0; fi

# --- SDK diagnosis (the historical breakage) ---------------------------------
MUSA_HOME=${MUSA_HOME:-/usr/local/musa}
[ -d "$MUSA_HOME" ] || { echo "FATAL: no $MUSA_HOME — is this the MUSA image?"; exit 1; }
for h in musa_blk.h successor.h musa_runtime.h; do
    found=$(find "$MUSA_HOME" /usr/include -name "$h" 2>/dev/null | head -1)
    if [ -n "$found" ]; then
        d=$(dirname "$found"); echo "[build] $h -> $found"
        export CPATH="${CPATH:+$CPATH:}$d"
        export CPLUS_INCLUDE_PATH="${CPLUS_INCLUDE_PATH:+$CPLUS_INCLUDE_PATH:}$d"
    else
        echo "[build] WARN: $h NOT FOUND — build will likely fail on it; install the matching musa toolkit first"
    fi
done

[ -d "$SRC/.git" ] || git clone --depth 1 https://github.com/ggml-org/llama.cpp "$SRC" \
    || { echo "FATAL: clone failed (mirror?)"; exit 1; }
jobs=$(nproc); [ "$jobs" -gt 8 ] && jobs=8
echo "[build] cmake configure (GGML_MUSA, -j$jobs)"
cmake -S "$SRC" -B "$SRC/build" -DGGML_MUSA=1 -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release \
  && cmake --build "$SRC/build" --target llama-server llama-cli -j"$jobs"
rc=$?
if [ $rc -eq 0 ] && [ -x "$BIN" ]; then echo "[build] OK: $BIN"; exit 0; fi
echo "[build] FAILED rc=$rc — tail of build.log:"
tail -40 "$LOGS/build.log"
exit $rc
