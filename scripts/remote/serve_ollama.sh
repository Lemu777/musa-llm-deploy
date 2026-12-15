#!/usr/bin/env bash
# serve_ollama.sh — ollama-musa engine stack bring-up (called by serve.sh).
# ollama serve :8081 -> zero-copy GGUF import as qwen4u -> prewarm ->
# claude_proxy :8082 (OpenAI + Anthropic dialects, model aliased to qwen4u).
# Tunnel + smoke + state stay in serve.sh.
#
# Lessons encoded here:
#  [L7]  pgrep guards adopt foreign engines: a manually-started `ollama serve`
#        (default OLLAMA_MODELS=~/.ollama) satisfies the old pgrep check, so the
#        correct-env engine never starts and /api/tags stays empty forever.
#        -> verify the running engine's /proc environ before trusting it.
#  [L15] smoke-before-warm is a false negative: first load of 36GB takes
#        minutes; poll /api/ps instead of curl-failing immediately.
#  [L14] every remote API call may hit a flaky tunnel — always retry.
set -u
ROOT=/root/autodl-tmp/qwen-deploy
LOGS=$ROOT/logs
STATE=$ROOT/state.json
O=$ROOT/ollama
OBIN=${OLLAMA_BIN:-$O/bin/ollama}
[ -x "$OBIN" ] || OBIN=$(command -v ollama 2>/dev/null || echo "$O/bin/ollama")
GGUF=${GGUF_PATH:-$ROOT/models/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf}
export GGUF_PATH="$GGUF"
export OLLAMA_HOST=127.0.0.1:8081
export OLLAMA_MODELS=$ROOT/models
export OLLAMA_KEEP_ALIVE=-1          # never unload the 36GB model
export OLLAMA_NUM_PARALLEL=2
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_CONTEXT_LENGTH="${OLLAMA_CONTEXT_LENGTH:-16384}"

mkdir -p "$LOGS" "$OLLAMA_MODELS"
log() { echo "[serve_ollama $(date +%F\ %T)] $*" >> "$LOGS/serve.log"; }

# ---- 1. engine (with env-ownership verification) -------------------------------
engine_ok() { curl -s -m 3 http://127.0.0.1:8081/api/tags >/dev/null 2>&1; }

running_engine_mine() {
    for p in $(pgrep -x ollama 2>/dev/null); do
        grep -qz "OLLAMA_MODELS=$OLLAMA_MODELS" "/proc/$p/environ" 2>/dev/null && return 0
    done
    return 1
}

if pgrep -x ollama >/dev/null 2>&1 && ! running_engine_mine; then
    log "foreign ollama detected (wrong OLLAMA_MODELS) — killing to restart with ours"
    pkill -x ollama; sleep 2
fi
engine_ok || nohup "$OBIN" serve >>"$LOGS/ollama.log" 2>&1 &

for _ in $(seq 1 60); do engine_ok && break; sleep 2; done
engine_ok || { log "FATAL: ollama API not reachable"; exit 1; }

# ---- 2. model import (zero-copy, idempotent) ---------------------------------
tags() { curl -s -m 5 http://127.0.0.1:8081/api/tags; }
if ! tags | grep -q 'qwen4u'; then
    log "importing qwen4u (hardlink manifest import) ..."
    python3 "$ROOT/scripts/import_hardlink.py" >>"$LOGS/ollama.log" 2>&1 || \
        log "import failed (see ollama.log) — arch pre-check: run scripts/remote/check_arch.py"
    for _ in $(seq 1 10); do tags | grep -q 'qwen4u' && break; sleep 3; done
fi
tags | grep -q 'qwen4u' || log "WARN: qwen4u still not listed — check engine arch support"

# ---- 3. prewarm + wait for actual load (lesson 15) -----------------------------
if ! curl -s -m 5 http://127.0.0.1:8081/api/ps | grep -q 'qwen4u'; then
    curl -s -m 900 http://127.0.0.1:8081/api/generate \
        -d '{"model":"qwen4u","prompt":"hi","stream":false,"options":{"num_predict":4}}' \
        >>"$LOGS/ollama.log" 2>&1 &
fi
(   # warm-wait watcher: state flips to "ready" only when weights are resident
    for _ in $(seq 1 240); do
        curl -s -m 5 http://127.0.0.1:8081/api/ps | grep -q 'qwen4u' || { sleep 5; continue; }
        python3 - "$STATE" <<'PY' 2>/dev/null
import json, sys, datetime
p = sys.argv[1]
try: s = json.load(open(p))
except Exception: s = {}
s["loaded"] = True
s["loaded_at"] = datetime.datetime.now().strftime("%F %T")
json.dump(s, open(p, "w"), indent=1, ensure_ascii=False)
PY
        log "model weights resident in VRAM"
        break
    done
) &

# ---- 4. gateway ---------------------------------------------------------------
if ! pgrep -f "claude_proxy.py" >/dev/null; then
    (cd "$ROOT/scripts" && UPSTREAM=http://127.0.0.1:8081 PORT=8082 \
        PROXY_KEY="${PROXY_KEY:-}" UPSTREAM_MODEL="${OLLAMA_MODEL:-qwen4u}" \
        nohup python3 claude_proxy.py >>"$LOGS/proxy.log" 2>&1 &)
fi
for _ in $(seq 1 10); do
    curl -s -m 3 http://127.0.0.1:8082/health >/dev/null 2>&1 && break; sleep 2
done
pgrep -f "claude_proxy.py" >/dev/null || { log "FATAL: proxy failed"; exit 1; }
log "ollama stack up (8081 engine / 8082 gateway)"
