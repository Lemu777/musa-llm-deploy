#!/usr/bin/env bash
# install_runtime.sh — one-shot engine installer for the runtime package.
# Platform auto-detect: mx-smi/Moore Threads PCI -> musa, nvidia-smi -> cuda,
# Darwin -> mac. Installs the PREBUILT engine (zero compile) from the local
# bin/ cache first, then the manifest URL. MUSA with a NEW-arch model
# (qwen4exp/qwen3next) additionally needs scripts/remote/build_musa.sh —
# run it in cardless mode (references/PLAN.md).
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
ROOT=${DEPLOY_ROOT:-/root/autodl-tmp/qwen-deploy}
CACHE=$DIR/bin
mkdir -p "$ROOT/ollama"

platform() {
    command -v mx-smi >/dev/null 2>&1 && { echo musa; return; }
    command -v mthreads-gmi >/dev/null 2>&1 && { echo musa; return; }
    lspci 2>/dev/null | grep -qi "Moore Threads" && { echo musa; return; }
    command -v nvidia-smi >/dev/null 2>&1 && { echo cuda; return; }
    [ "$(uname)" = "Darwin" ] && { echo mac; return; }
    echo cpu
}
fetch() { # fetch <url> <out>  (ghfast mirror fallback)
    local u=$1 o=$2
    curl -sfL --retry 3 -o "$o" "$u" || curl -sfL --retry 2 -o "$o" "https://ghfast.top/$u"
}

P=$(platform); echo "[install] platform=$P"
MF=$DIR/manifests/$P.env
[ -f "$MF" ] || { echo "no manifest for $P ($MF)"; exit 1; }
# shellcheck disable=SC1090
. "$MF"

case "$P" in
musa)
    if [ -n "${OLLAMA_MUSA_URL:-}" ] && [ ! -x "$ROOT/ollama/bin/ollama" ]; then
        f=$CACHE/ollama-musa.tgz
        [ -f "$f" ] || fetch "$OLLAMA_MUSA_URL" "$f"
        tar -xzf "$f" -C "$ROOT/ollama" --strip-components=1
    fi
    echo "[install] stock ollama-musa ready (OLD-arch models only)."
    echo "  New-arch model (qwen4exp/qwen3next)? Run FIRST in cardless mode:"
    echo "    bash $DIR/scripts/remote/build_musa.sh"
    ;;
cuda)
    f=$CACHE/ollama-linux.tar.zst
    [ -f "$f" ] || fetch "${OLLAMA_URL:?manifest lacks OLLAMA_URL}" "$f"
    tar --zstd -xf "$f" -C "$ROOT/ollama"
    echo "[install] ollama (CUDA) ready -> $ROOT/ollama/bin/ollama"
    ;;
mac)
    f=$CACHE/ollama-darwin.tgz
    [ -f "$f" ] || fetch "${OLLAMA_URL:?manifest lacks OLLAMA_URL}" "$f"
    mkdir -p "$ROOT/ollama" && tar -xzf "$f" -C "$ROOT/ollama" --strip-components=1
    echo "[install] ollama (Metal) ready"
    ;;
*) echo "platform '$P' has no prebuilt engine — use build_musa.sh track"; exit 1 ;;
esac
echo "[install] done. Next: bash $DIR/scripts/remote/serve.sh"
