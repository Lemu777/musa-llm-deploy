#!/usr/bin/env bash
# serve.sh [platform|sshr|frp] [tunnel-args...] — carded-mode (有卡) full start.
#
# Engine (default ollama): MooreThreads' official ollama-musa prebuilt runtime.
# Mainline llama.cpp compiles on MUSA 5.2.0 but llama-server CRASHES at startup
# (softmax kernel >48KB dynamic shared memory rejected by the S4000 driver) —
# set ENGINE=llama only for experiments on images where that got fixed.
#
# Flow: GPU check -> engine (fetch+import if needed) -> gateway :8082
#       -> tunnel -> smoke both API dialects -> state=serving.
# Idempotent: safe to call repeatedly / from onboot.sh.
set -uo pipefail

ROOT=/root/autodl-tmp/qwen-deploy
LOGS=$ROOT/logs
STATE=$ROOT/state.json
MODEL_DIR=$ROOT/models
[ -f "$ROOT/frps.env" ] && { set -a; . "$ROOT/frps.env"; set +a; }   # export tunnel/key vars to child scripts
MODEL_NAME="${OLLAMA_MODEL:-qwen4u}"
export PATH="/usr/local/musa/bin:$PATH"
UPSTREAM=http://127.0.0.1:8081

MODE="${1:-${TUNNEL_MODE:-platform}}"; shift || true
PROXY_PORT=$([ "$MODE" = platform ] && echo 6006 || echo 8082)
PROXY_KEY="${PROXY_KEY:-}"
export UPSTREAM PORT="$PROXY_PORT" PROXY_KEY

mkdir -p "$LOGS"
exec >>"$LOGS/serve.log" 2>&1
cd "$ROOT"
log() { echo "[serve $(date +%F\ %T)] $*"; }
log "=== serve start (mode=$MODE engine=${ENGINE:-ollama}) host=$(hostname) up=$(uptime -p 2>/dev/null || echo '?') ==="

state_set() {
    python3 - "$STATE" "$1" "$2" <<'PY'
import json, os, sys, time
p, k, v = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(p)) if os.path.exists(p) else {}
d[k] = v; d["updated_at"] = time.strftime("%F %T")
json.dump(d, open(p, "w"), indent=1)
PY
}

state_get() { # <key> <default> — read tuned.* etc.
    python3 - "$STATE" "$1" "$2" <<'PY'
import json, os, sys
p, k, d = sys.argv[1:4]
try: v = json.load(open(p)).get(k, d)
except Exception: v = d
print(d if v in ("", None) else v)
PY
}

# ---- 1. GPU present? --------------------------------------------------------
# Evidence chain (any one suffices): mx-smi / mthreads-gmi -> lspci vendor ->
# engine discovery. NOTE: on MUSA 5.2-server driver stacks the compute path is
# the /dev/mtgpu.N misc device — /dev/musa* ABSENCE is NOT evidence of no GPU.
mxs=$(mx-smi 2>/dev/null || mthreads-gmi 2>&1 || true)
if ! echo "$mxs" | grep -qiE "MTT|S[0-9]{3,4}|GPU"; then
    if lspci 2>/dev/null | grep -qi "Moore Threads"; then
        mxs="GPU via PCI: $(lspci | grep -i 'Moore Threads' | head -1 | sed 's/^ *//')"
    else
        log "FATAL: no MUSA GPU visible."
        log "  (a) If the instance was recently RESET/RECREATED: providers assign a"
        log "      NEW ssh port per incarnation — verify \`hostname\` before blaming hw."
        log "  (b) Otherwise switch the instance to carded mode (有卡模式) first."
        echo "$mxs" | tail -3
        exit 2
    fi
fi
log "GPU ok: $mxs"

# ---- 2. engine ---------------------------------------------------------------
if [ "${ENGINE:-ollama}" = "ollama" ]; then
    if [ ! -x "$ROOT/ollama/bin/ollama" ]; then
        bash "$ROOT/scripts/fetch_ollama.sh" || { state_set engine_ok false; log "FATAL: ollama fetch failed"; exit 1; }
    fi
    state_set engine ollama; state_set engine_ok true
    bash "$ROOT/scripts/serve_ollama.sh" || { log "FATAL: ollama stack"; exit 1; }
else
    # ---- legacy llama.cpp path (known startup crash on MUSA 5.2.0) ----------
    SRC=$ROOT/llama.cpp
    BIN=$SRC/build/bin/llama-server
    SHARD1=$MODEL_DIR/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00001-of-00002.gguf
    SINGLE=$MODEL_DIR/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf
    [ -f "$SINGLE" ] && SHARD1="$SINGLE"
    state_set engine llama
    if [ ! -x "$BIN" ]; then
        log "building via build_musa.sh (SDK diagnosis + MUSA backend; run this in cardless mode next time)"
        bash "$ROOT/scripts/build_musa.sh" || { state_set build_ok false; log "FATAL: build failed (see logs/build.log)"; exit 1; }
        state_set build_ok true
    fi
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
        # v4 device-profile ladder (devices.json via probe_device.py):
        # per-platform optimal fa/KV/parallel/batch/threads prefilled from
        # the matched profile; bench_tune measured tuned.* overrides the
        # static profile on every rung. Rungs are ctx:fa:ctk:ctv:spec; each
        # failure degrades one notch; the last rung is always the safe
        # fallback (fa off, KV f16, no MTP).
        DEV_FA=""; DEV_CTK=""; DEV_CTV=""; DEV_PARALLEL=""; DEV_LADDER=""
        DEV_BARGS=""; DEV_TARGS=""; DEV_EXTRA=""; DEV_MTP=1
        PROBE="$ROOT/scripts/remote/probe_device.py"
        if [ -f "$PROBE" ] \
           && DEVOUT=$(python3 "$PROBE" --serve 2>>"$LOGS/probe.log") \
           && [ -n "$DEVOUT" ]; then
            eval "$DEVOUT"
            log "device profile: ${DEV_PROFILE:-none} (devices.json)"
        else
            log "device probe unavailable - using MUSA defaults"
        fi
        T_FA=$(state_get tuned.fa ""); T_CTK=$(state_get tuned.ctk "")
        T_CTV=$(state_get tuned.ctv "")
        T_B=$(state_get tuned.b "");  T_UB=$(state_get tuned.ub "")
        BARGS="${DEV_BARGS:-}"; [ -n "$T_B" ] && [ -n "$T_UB" ] \
            && BARGS="-b $T_B -ub $T_UB"
        SARGS=""
        if [ "${MTP:-${DEV_MTP:-1}}" = 1 ] \
           && CHKA=$(ls "$ROOT/scripts/check_arch.py" "$ROOT/scripts/remote/check_arch.py" 2>/dev/null | head -1) \
           && python3 "$CHKA" --has-mtp "$SHARD1" >/dev/null 2>&1; then
            SARGS="--spec-type draft-mtp"; state_set mtp on
        fi
        PAR="${LLAMA_PARALLEL:-${DEV_PARALLEL:-4}}"
        LADDER="${DEV_LADDER:-262144:1:q8_0:f16:1 131072:0:q8_0:f16:1 131072:0:f16:f16:0 65536:0:f16:f16:0 32768:0:f16:f16:0 16384:0:f16:f16:0}"
        if [ -n "$T_FA" ] || [ -n "$T_CTK" ]; then
            NEWL=""
            for rung in $LADDER; do
                IFS=':' read -r ctx fa ctk ctv spec <<<"$rung"
                NEWL+="${ctx}:${T_FA:-$fa}:${T_CTK:-$ctk}:${T_CTV:-$ctv}:${spec} "
            done
            LADDER="${NEWL% }"
            log "tuned.* (bench_tune) overrides profile on all rungs"
        fi
        started=""
        XARGS="${DEV_EXTRA:--ngl 999}"
        for rung in $LADDER; do
            IFS=':' read -r ctx fa ctk ctv spec <<<"$rung"
            faflag=on; [ "$fa" = 0 ] && faflag=off
            sp=""; [ "$spec" = 1 ] && sp="$SARGS"
            log "llama-server rung ctx=$ctx fa=$faflag ctk=$ctk ctv=$ctv spec=$spec parallel=$PAR"
            nohup "$BIN" -m "$SHARD1" -c "$ctx" --parallel "$PAR" $BARGS \
                  -fa "$faflag" -ctk "$ctk" -ctv "$ctv" $sp $DEV_TARGS $XARGS \
                  --host 0.0.0.0 --port 8081 \
                  ${LLAMA_API_KEY:+--api-key "$LLAMA_API_KEY"} \
                  >>"$LOGS/llama-server.log" 2>&1 &
            if wait_health 240; then started=$ctx; break; fi
            log "rung ctx=$ctx failed — degrading"
            pkill -f llama-server 2>/dev/null; sleep 3
        done
        [ -n "$started" ] || { log "FATAL: llama-server failed at every rung"; state_set phase ready; exit 1; }
        log "llama-server up, ctx=$started"
        state_set ctx "$started"
    else
        log "llama-server already running"
    fi
    MODEL_NAME="${LLAMA_MODEL_NAME:-qwen}"
fi

# ---- 3. gateway (both engine paths end here) ----------------------------------
if ! pgrep -f "claude_proxy.py" >/dev/null; then
    (cd "$ROOT/scripts" && UPSTREAM=$UPSTREAM PORT=$PROXY_PORT PROXY_KEY="$PROXY_KEY" \
        UPSTREAM_MODEL="$MODEL_NAME" \
        nohup python3 claude_proxy.py >>"$LOGS/proxy.log" 2>&1 &)
    sleep 2
fi
pgrep -f claude_proxy.py >/dev/null \
    || { log "FATAL: proxy failed"; tail -5 "$LOGS/proxy.log"; exit 1; }
log "proxy up on :$PROXY_PORT (OpenAI + Claude dialects)"

# ---- 4. public tunnel ----------------------------------------------------------
bash "$ROOT/scripts/tunnel.sh" "$MODE" "$@"

# ---- 5. smoke test both dialects ------------------------------------------------
base="http://127.0.0.1:$PROXY_PORT"
ok_openai=0; ok_claude=0
[ -n "$PROXY_KEY" ] && H_AUTH=(-H "Authorization: Bearer $PROXY_KEY") || H_AUTH=()
curl -sf "${H_AUTH[@]}" "$base/v1/chat/completions" -H 'Content-Type: application/json' \
     -d "{\"model\":\"$MODEL_NAME\",\"max_tokens\":8,\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}]}" >/dev/null \
    && ok_openai=1
curl -sf "${H_AUTH[@]}" "$base/v1/messages" -H 'Content-Type: application/json' \
     -H 'anthropic-version: 2023-06-01' \
     -d "{\"model\":\"$MODEL_NAME\",\"max_tokens\":8,\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}]}" >/dev/null \
    && ok_claude=1
log "smoke: openai=$ok_openai claude=$ok_claude"

state_set phase serving
state_set proxy_port "$PROXY_PORT"
state_set tunnel_mode "$MODE"
log "=== serving === (public endpoint depends on tunnel mode — see tunnel log)"

# ---- 7. self-heal watchdog -----------------------------------------------------
# Platform-side rsync (disk clone/migration) can wipe models/manifests+blobs while
# leaving the source GGUF intact. Heal every 60s: restore symlink + re-import.
nohup bash -c 'while true; do
  sleep 60
  pgrep -x ollama >/dev/null || continue
  curl -sf http://127.0.0.1:8081/api/tags 2>/dev/null | grep -q qwen4u && continue
  GG="'$ROOT'/models/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf"
  SRC=/root/autodl-tmp/Qwen4-35B/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf
  [ -e "$GG" ] || ln -sf "$SRC" "$GG"
  echo "[heal $(date +%T)] re-importing" >> "'$LOGS'/heal.log"
  GGUF_PATH="$GG" OLLAMA_MODELS="'$ROOT'/models" python3 "'$ROOT'/scripts/import_hardlink.py" >> "'$LOGS'/heal.log" 2>&1
done' >/dev/null 2>&1 &

[ "$ok_openai" = 1 ] && [ "$ok_claude" = 1 ]
