#!/usr/bin/env bash
# bench_tune.sh — auto-tune the llama.cpp engine on the card (Strata's
# automatic-tuning idea): scan fa x kv-quant x batch with llama-bench and
# store the winner in state.json tuned.*; serve.sh adopts it on next start.
# CARDED mode, after build_musa.sh. Env: BENCH_MATRIX ("fa|ctk|ctv|b|ub ..."),
# REPS, PROBE_P, PROBE_N. Expect ~1-2 min per config on an S4000.
set -uo pipefail
ROOT=/root/autodl-tmp/qwen-deploy
STATE=$ROOT/state.json
LOGS=$ROOT/logs; mkdir -p "$LOGS"
MODEL=${1:-$(ls "$ROOT"/models/*00001-of-*.gguf "$ROOT"/models/*.gguf 2>/dev/null | head -1)}
[ -n "$MODEL" ] && [ -f "$MODEL" ] || { echo "FATAL: no GGUF under $ROOT/models"; exit 1; }
BIN=${LLAMA_BENCH:-$ROOT/llama.cpp/build/bin/llama-bench}
[ -x "$BIN" ] || { echo "FATAL: no llama-bench ($BIN) — run build_musa.sh first"; exit 1; }
PICK=$(ls "$ROOT/scripts/tune_pick.py" "$ROOT/scripts/remote/tune_pick.py" 2>/dev/null | head -1)
[ -n "$PICK" ] || { echo "FATAL: tune_pick.py missing"; exit 1; }

REPS=${REPS:-2}; PROBE_P=${PROBE_P:-512}; PROBE_N=${PROBE_N:-128}
# default matrix: V-quant requires fa; K-quant alone works with fa off;
# f16 baseline for comparison (borrowed from Strata's KV-quant findings).
MATRIX=${BENCH_MATRIX:-"1|q8_0|q8_0|2048|512 1|q8_0|f16|2048|512 0|q8_0|f16|2048|512 1|f16|f16|2048|512 1|q8_0|q8_0|1024|256 1|q8_0|q8_0|4096|1024"}
CSV=$LOGS/bench_raw.csv; : > "$CSV"
echo "[tune] model=$MODEL probe pp$PROBE_P/tg$PROBE_N reps=$REPS"
for cfg in $MATRIX; do
    IFS='|' read -r fa ctk ctv b ub <<<"$cfg"
    echo "[tune] run fa=$fa ctk=$ctk ctv=$ctv b=$b ub=$ub"
    "$BIN" -m "$MODEL" -fa "$fa" -ctk "$ctk" -ctv "$ctv" -b "$b" -ub "$ub" \
        -p "$PROBE_P" -n "$PROBE_N" -r "$REPS" -o csv >>"$CSV" 2>>"$LOGS/bench_err.log" \
        || echo "[tune] WARN: that config failed (bench_err.log) — skipped"
done
python3 "$PICK" "$CSV" "$STATE"
