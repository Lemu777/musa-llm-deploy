#!/usr/bin/env bash
# prepare.sh — cardless-mode (无卡模式) full preparation. Runs on ~0.5 CPU core
# with a 2GB cgroup memory cap: installs deps, downloads the model, clones
# llama.cpp and attempts a low-parallel MUSA build. Everything is idempotent —
# re-running skips finished steps, so a killed prep resumes from state.json.
#
# Costs nothing: run this BEFORE switching to the expensive carded instance.
set -uo pipefail

ROOT=/root/autodl-tmp/qwen-deploy
LOGS=$ROOT/logs
STATE=$ROOT/state.json
MODEL_DIR=$ROOT/models
SRC=$ROOT/llama.cpp
BUILD=$SRC/build
BIN=$BUILD/bin/llama-server

REPO_URL="${LLAMA_CPP_URL:-https://github.com/ggml-org/llama.cpp}"
MIRROR_BASE="${HF_MIRROR:-https://hf-mirror.com/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/resolve/main}"
SHARD1="Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00001-of-00002.gguf"
SHARD2="Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00002-of-00002.gguf"
SINGLE="Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf"
SINGLE_URL="$MIRROR_BASE/recompute-20261205/gguf/$SINGLE"
SINGLE_SEED="/root/autodl-tmp/Qwen4-35B/$SINGLE"   # previously downloaded copy
JOBS="${PREP_JOBS:-2}"   # cardless: 0.5 core / 2GB — keep it low
export PATH="/usr/local/musa/bin:$PATH"

mkdir -p "$LOGS" "$MODEL_DIR" "$ROOT/scripts"
exec >>"$LOGS/prepare.log" 2>&1
cd "$ROOT"

log() { echo "[prep $(date +%F\ %T)] $*"; }

state_set() { # key value — string values only
    python3 - "$STATE" "$1" "$2" <<'PY'
import json, os, sys, time
p, k, v = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(p)) if os.path.exists(p) else {}
d[k] = v; d["updated_at"] = time.strftime("%F %T")
json.dump(d, open(p, "w"), indent=1)
PY
}

# AutoDL academic acceleration for github (harmless elsewhere).
[ -f /etc/network_turbo ] && . /etc/network_turbo || true

log "=== environment report ==="
log "cpu: $(nproc) | cgroup mem: $(cat /sys/fs/cgroup/memory.max 2>/dev/null || echo n/a) | disk: $(df -h /root/autodl-tmp | awk 'NR==2{print $4}') free"
state_set phase building

# ---- 1. deps -------------------------------------------------------------
if ! python3 -c "import aiohttp" 2>/dev/null; then
    log "installing aiohttp (sjtu mirror)"
    pip3 install -q -i https://mirror.sjtu.edu.cn/pypi/web/simple aiohttp \
        || pip3 install -q -i https://pypi.tuna.tsinghua.edu.cn/simple aiohttp
fi
python3 -c "import aiohttp" && state_set deps_ok true || { state_set deps_ok false; log "FATAL aiohttp"; exit 1; }

if ! command -v sshpass >/dev/null; then
    apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq sshpass cron >/dev/null 2>&1 || log "apt install skipped (non-apt image)"
fi
command -v sshpass >/dev/null || log "WARN: sshpass missing — ssh-r reverse tunnel mode will not work"

# frpc pre-install for frp tunnel mode (used by tunnel.sh at serve time)
if ! command -v frpc >/dev/null 2>&1; then
    curl -sfL "https://ghfast.top/https://github.com/fatedier/frp/releases/download/v0.61.1/frp_0.61.1_linux_amd64.tar.gz" \
        -o /tmp/frp.tgz && tar -xzf /tmp/frp.tgz -C /tmp \
        && install /tmp/frp_0.61.1_linux_amd64/frpc /usr/local/bin/frpc \
        && log "frpc pre-installed" || log "WARN frpc install failed — tunnel.sh will retry at serve time"
fi

# ---- 2. swap (best effort; container may lack CAP_SYS_ADMIN) --------------
if ! swapon --show 2>/dev/null | grep -q qwen-swap; then
    fallocate -l 2G "$ROOT/qwen-swap" && chmod 600 "$ROOT/qwen-swap" \
        && mkswap -q "$ROOT/qwen-swap" && swapon "$ROOT/qwen-swap" \
        && log "swap 2G enabled" || log "swap not permitted — continuing without"
fi

# ---- 3. model: prefer single-file GGUF (zero-download path) ----------------
if [ ! -f "$MODEL_DIR/$SINGLE" ] && [ -f "$SINGLE_SEED" ]; then
    ln -sf "$SINGLE_SEED" "$MODEL_DIR/$SINGLE" && log "linked seed copy -> $MODEL_DIR/$SINGLE"
fi
# authoritative size via Content-Range (needs -L: hf-mirror 302s to CDN;
# without it the header is missing and the probe returns empty)
remote_cl=$(curl -sL --max-time 30 -r 0-0 -o /dev/null -D - "$SINGLE_URL" | tr -d '\r' \
    | awk 'BEGIN{IGNORECASE=1} /^content-range/{n=split($2,a,"/"); print a[n]}' | tail -1)
if [ -f "$MODEL_DIR/$SINGLE" ] && [ -n "$remote_cl" ] \
   && [ "$(stat -Lc%s "$MODEL_DIR/$SINGLE")" = "$remote_cl" ]; then
    log "single-file model complete ($remote_cl bytes) — download skipped"
elif [ -f "$MODEL_DIR/$SINGLE" ]; then
    have=$(stat -Lc%s "$MODEL_DIR/$SINGLE"); log "resuming single-file at $have/${remote_cl:-?}"
    # curl -C - at full size gets 416 (range beyond EOF) — that is SUCCESS, not
    # failure. Cross-check: Range: <have>- returns 416 only if nothing remains.
    if ! curl -fL --retry 10 --retry-delay 5 -C - -o "$MODEL_DIR/$SINGLE" "$SINGLE_URL"; then
        code=$(curl -sL --max-time 60 -r "$have-" -o /dev/null -w '%{http_code}' "$SINGLE_URL" || echo x)
        if [ "$code" = "416" ] || { [ -n "$remote_cl" ] && [ "$have" = "$remote_cl" ]; }; then
            log "416 at full size — model already complete ($have bytes)"
        else
            state_set model_ok false; log "FATAL single-file download (code=$code)"; exit 1
        fi
    fi
    [ "$(stat -Lc%s "$MODEL_DIR/$SINGLE")" -ge 1000000000 ] \
        || { state_set model_ok false; log "FATAL model suspiciously small"; exit 1; }
    log "single-file model verified complete"
else
    for f in "$SHARD1" "$SHARD2"; do
        log "downloading $f"
        bash "$ROOT/scripts/dl_model.sh" "$MIRROR_BASE/$f" "$MODEL_DIR/$f" "${DL_PARTS:-16}" \
            && log "ok $f" || { state_set model_ok false; log "FATAL download $f"; exit 1; }
    done
fi
state_set model_ok true
state_set model_file "$([ -f "$MODEL_DIR/$SINGLE" ] && echo "$SINGLE" || echo "$SHARD1")"

# ---- 4/5. engine runtime -----------------------------------------------------
# Default: MooreThreads' official ollama-musa prebuilt (121MB, minutes, zero
# compile). Mainline llama.cpp compiles on MUSA 5.2.0 but its server crashes at
# startup (softmax >48KB dynamic shared mem rejected by S4000 driver) — building
# it cardless for ~80 minutes is wasted effort. Set LLAMA_FALLBACK=1 only for
# experiments on images where the crash is fixed.
if [ "${LLAMA_FALLBACK:-0}" = 1 ]; then
    if [ -x "$BIN" ]; then
        state_set build_ok true
    elif command -v mcc >/dev/null 2>&1; then
        log "cmake configure (GGML_MUSA=1, legacy llama.cpp path)"
        cmake -S "$SRC" -B "$BUILD" -DGGML_MUSA=1 -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release \
            && cmake --build "$BUILD" --target llama-server -j"$JOBS" \
            && state_set build_ok true || {
                state_set build_ok false
                log "build failed in cardless mode — will finish on first carded boot (serve.sh)"
            }
    else
        state_set build_ok false
        log "no MUSA toolkit visible in cardless mode — build deferred to carded boot"
    fi
    if [ ! -d "$SRC/.git" ]; then
        git clone -q --depth 1 "$REPO_URL" "$SRC" || { state_set clone_ok false; log "FATAL clone"; exit 1; }
    fi
    state_set clone_ok true
    state_set engine llama
else
    if bash "$ROOT/scripts/fetch_ollama.sh"; then
        state_set ollama_ok true; state_set engine ollama
    else
        state_set ollama_ok false
        log "WARN: ollama fetch failed now — serve.sh retries (single 121MB file, recovers fast)"
    fi
fi

# ---- 6. boot autostart -----------------------------------------------------
if command -v crontab >/dev/null 2>&1; then
    (crontab -l 2>/dev/null | grep -v "qwen-deploy/onboot.sh";
     echo "@reboot bash $ROOT/onboot.sh >> $LOGS/onboot.log 2>&1") | crontab - \
        && log "@reboot cron installed"
    (cron || service cron start) >/dev/null 2>&1 || log "cron daemon not startable — rely on platform boot script"
fi
log ">>> IMPORTANT: in the provider console set the boot script (开机脚本) to:"
log ">>> bash $ROOT/onboot.sh"
state_set onboot_hint "bash $ROOT/onboot.sh"

# ---- final -----------------------------------------------------------------
ok=$(python3 -c 'import json;print(json.load(open("'$STATE'")).get("ollama_ok",""))' 2>/dev/null)
okb=$(python3 -c 'import json;print(json.load(open("'$STATE'")).get("build_ok",""))' 2>/dev/null)
phase=$([ "$ok" = "true" ] || [ "$okb" = "true" ] && echo prepared || echo building)
state_set phase "$phase"
log "=== prepare done: phase=$phase engine=$(python3 -c 'import json;print(json.load(open("'$STATE'")).get("engine",""))' 2>/dev/null) ==="
log "=== prepare done: phase=$phase ==="
log "next: switch to carded mode (有卡), then: bash $ROOT/scripts/serve.sh  (or reboot; onboot.sh handles it)"
