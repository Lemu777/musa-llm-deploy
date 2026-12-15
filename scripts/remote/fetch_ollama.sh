#!/usr/bin/env bash
# fetch_ollama.sh — install MooreThreads' official ollama-musa prebuilt runtime.
# This is the DEFAULT engine: mainline llama.cpp compiles on MUSA 5.2.0 but its
# server crashes at startup (softmax kernel requests >48KB dynamic shared mem,
# S4000 driver rejects it). ollama-musa v0.11.7 ships a patched musa_v4 runner.
#
# Completion is verified by tar INTEGRITY, not byte size: mirrors return error
# pages or truncated streams that look like stalls; `tar tzf` is ground truth
# (a "frozen at N bytes" download is often already complete).
set -u
ROOT=/root/autodl-tmp/qwen-deploy
DST=$ROOT/ollama
TGZ=/tmp/ollama-musa.tgz
[ -x "$DST/bin/ollama" ] && { echo "[fetch] ollama already installed"; exit 0; }

if [ -f "$TGZ" ] && tar tzf "$TGZ" >/dev/null 2>&1; then
    echo "[fetch] reusing existing $TGZ"
else
    BASE="https://github.com/MooreThreads/ollama-musa/releases/download/v0.11.7/ollama-linux-amd64.tgz"
    ok=""
    for U in "${OLLAMA_TGZ_URL:-}" "https://ghfast.top/$BASE" "$BASE"; do
        [ -n "$U" ] || continue
        echo "[fetch] trying $U"
        curl -fL -C - --retry 8 --retry-delay 5 --speed-limit 20480 --speed-time 60 \
            -o "$TGZ" "$U" || { rm -f "$TGZ"; continue; }
        if tar tzf "$TGZ" >/dev/null 2>&1; then ok=1; break; fi
        echo "[fetch] archive invalid — next mirror"; rm -f "$TGZ"
    done
    [ -n "$ok" ] || { echo "[fetch] FATAL: no mirror produced a valid archive"; exit 1; }
fi

mkdir -p "$DST" && tar xzf "$TGZ" -C "$DST"
[ -x "$DST/bin/ollama" ] || { echo "[fetch] extract failed"; exit 1; }
echo "[fetch] installed $DST/bin/ollama ($(du -sh "$DST" | cut -f1))"
