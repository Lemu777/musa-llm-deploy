#!/usr/bin/env bash
# serve.sh [platform|sshr|frp] [tunnel-args...] — carded-mode (有卡) full start.
# Builds llama.cpp if the cardless attempt failed, starts llama-server with the
# largest context that fits in VRAM (auto-degrades 64k→16k on OOM), starts the
# OpenAI+Claude proxy, brings up the public tunnel, smoke-tests both APIs.
# Idempotent: safe to call repeatedly / from onboot.sh.
set -uo pipefail

ROOT=/root/autodl-tmp/qwen-deploy
LOGS=$ROOT/logs
STATE=$ROOT/state.json
MODEL_DIR=$ROOT/models
SRC=$ROOT/llama.cpp
BIN=$SRC/build/bin/llama-server
SHARD1=$MODEL_DIR/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00001-of-00002.gguf
UPSTREAM=http://127.0.0.1:8081

MODE="${1:-${TUNNEL_MODE:-platform}}"; shift || true
PROXY_PORT=$([ "$MODE" = platform ] && echo 6006 || echo 8082)
PROXY_KEY="${PROXY_KEY:-}"
export UPSTREAM PORT="$PROXY_PORT" PROXY_KEY

mkdir -p "$LOGS"
exec >>"$LOGS/serve.log" 2>&1
cd "$ROOT"
log "=== serve start (mode=$MODE) ==="

state_set() {
    python3 - "$STATE" "$1" "$2" <<'PY'
import json, os, sys, time
p, k, v = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(p)) if os.path.exists(p) else {}
d[k] = v; d["updated_at"] = time.strftime("%F %T")
json.dump(d, open(p, "w"), indent=1)
PY
}

# ---- 1. GPU present? --------------------------------------------------------
mxs=$(mx-smi 2>&1 || true)
if ! echo "$mxs" | grep -qiE "MTT|S[0-9]{3,4}|GPU"; then
    log "FATAL: no MUSA GPU visible — switch instance to carded mode (有卡模式) first"
    echo "$mxs" | tail -3
    exit 2
fi
log "GPU ok: $(echo "$mxs" | grep -iE 'MTT|S[0-9]{3,4}' | head -1)"

# ---- 2. build if the cardless attempt failed --------------------------------
if [ ! -x "$BIN" ]; then
    jobs=$(( $(nproc) > 8 ? 8 : $(nproc) ))
    log "building llama.cpp with -j$jobs (first carded boot only)"
    cmake -S "$SRC" -B "$SRC/build" -DGGML_MUSA=1 -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release \
        && cmake --build "$SRC/build" --target llama-server -j"$jobs" \
        || { state_set build_ok false; log "FATAL: build failed"; exit 1; }
    state_set build_ok true
fi

# ---- 3. llama-server with context auto-degrade -------------------------------
wait_health() { # $1=seconds
    for _ in $(seq 1 "$1"); do
        curl -sf "$UPSTREAM/health" >/dev/null 2>&1 && return 0
        pgrep -f "llama-server" >/dev/null || return 1
        sleep 2
    done
    return 1
}

if ! wait_health 5; then
    pkill -f llama-server 2>/dev/null; sleep 2
    started=""
    for ctx in 65536 49152 32768 16384; do
        log "starting llama-server ctx=$ctx"
        nohup "$BIN" -m "$SHARD1" -c "$ctx" -ngl 999 --parallel 4 \
              --host 0.0.0.0 --port 8081 -fa off \
              ${LLAMA_API_KEY:+--api-key "$LLAMA_API_KEY"} \
              >>"$LOGS/llama-server.log" 2>&1 &
        if wait_health 240; then started=$ctx; break; fi
        log "ctx=$ctx failed (OOM?) — degrading"
        pkill -f llama-server 2>/dev/null; sleep 3
    done
    [ -n "$started" ] || { log "FATAL: llama-server failed at every ctx size"; state_set phase ready; exit 1; }
    log "llama-server up, ctx=$started"
    state_set ctx "$started"
else
    log "llama-server already running"
fi

# ---- 4. Claude/OpenAI proxy ---------------------------------------------------
if ! pgrep -f "claude_proxy.py" >/dev/null; then
    nohup python3 "$ROOT/scripts/claude_proxy.py" >>"$LOGS/proxy.log" 2>&1 &
    sleep 2
fi
pgrep -f claude_proxy.py >/dev/null \
    || { log "FATAL: proxy failed"; tail -5 "$LOGS/proxy.log"; exit 1; }
log "proxy up on :$PROXY_PORT (OpenAI + Claude dialects)"

# ---- 5. public tunnel ----------------------------------------------------------
bash "$ROOT/scripts/tunnel.sh" "$MODE" "$@"

# ---- 6. smoke test both dialects ------------------------------------------------
base="http://127.0.0.1:$PROXY_PORT"
ok_openai=0; ok_claude=0
[ -n "$PROXY_KEY" ] && H_AUTH=(-H "Authorization: Bearer $PROXY_KEY") || H_AUTH=()
curl -sf "${H_AUTH[@]}" "$base/v1/chat/completions" -H 'Content-Type: application/json' \
     -d '{"model":"qwen","max_tokens":8,"messages":[{"role":"user","content":"ping"}]}' >/dev/null \
    && ok_openai=1
curl -sf "${H_AUTH[@]}" "$base/v1/messages" -H 'Content-Type: application/json' \
     -H 'anthropic-version: 2023-06-01' \
     -d '{"model":"qwen","max_tokens":8,"messages":[{"role":"user","content":"ping"}]}' >/dev/null \
    && ok_claude=1
log "smoke: openai=$ok_openai claude=$ok_claude"

state_set phase serving
state_set proxy_port "$PROXY_PORT"
state_set tunnel_mode "$MODE"
log "=== serving === (public endpoint depends on tunnel mode — see tunnel log)"
[ "$ok_openai" = 1 ] && [ "$ok_claude" = 1 ]
