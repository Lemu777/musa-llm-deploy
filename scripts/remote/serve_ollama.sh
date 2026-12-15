#!/usr/bin/env bash
# serve_ollama.sh — ollama-musa engine stack bring-up (called by serve.sh).
# ollama serve :8081 -> zero-copy GGUF import as qwen4u -> prewarm ->
# claude_proxy :8082 (OpenAI + Anthropic dialects, model aliased to qwen4u).
# Tunnel + smoke + state stay in serve.sh.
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

# ---- 1. engine ---------------------------------------------------------------
pgrep -x ollama >/dev/null 2>&1 || pgrep -f "ollama serve" >/dev/null || \
    nohup "$OBIN" serve >>"$LOGS/ollama.log" 2>&1 &

for _ in $(seq 1 60); do
    curl -s http://127.0.0.1:8081/api/tags >/dev/null 2>&1 && break
    sleep 2
done
curl -s http://127.0.0.1:8081/api/tags >/dev/null 2>&1 \
    || { log "FATAL: ollama API not reachable"; exit 1; }

# ---- 2. model import (zero-copy, idempotent) ---------------------------------
if ! curl -s http://127.0.0.1:8081/api/tags | grep -q '"name":"qwen4u"'; then
    log "importing qwen4u (hardlink manifest import) ..."
    python3 "$ROOT/scripts/import_hardlink.py" >>"$LOGS/ollama.log" 2>&1
    sleep 2
fi

# ---- 3. prewarm: load weights into VRAM in the background --------------------
curl -s http://127.0.0.1:8081/api/generate \
    -d '{"model":"qwen4u","prompt":"hi","stream":false,"options":{"num_predict":4}}' \
    >>"$LOGS/ollama.log" 2>&1 &

# ---- 4. gateway ---------------------------------------------------------------
if ! pgrep -f "claude_proxy.py" >/dev/null; then
    (cd "$ROOT/scripts" && UPSTREAM=http://127.0.0.1:8081 PORT=8082 \
        PROXY_KEY="${PROXY_KEY:-}" UPSTREAM_MODEL="${OLLAMA_MODEL:-qwen4u}" \
        nohup python3 claude_proxy.py >>"$LOGS/proxy.log" 2>&1 &)
fi
sleep 2
pgrep -f "claude_proxy.py" >/dev/null || { log "FATAL: proxy failed"; exit 1; }
log "ollama stack up (8081 engine / 8082 gateway)"
