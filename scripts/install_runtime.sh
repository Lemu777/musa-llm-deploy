#!/usr/bin/env bash
# install_runtime.sh — one-shot engine installer for the runtime package.
# Platform auto-detect: mx-smi/Moore Threads PCI -> musa, nvidia-smi -> cuda,
# Darwin -> mac. Fetch order per component: local bin/ cache -> Lemu777
# release mirror -> upstream; EVERY download is sha256-verified (a corrupt or
# truncated archive used to masquerade as success — see lessons.md).
# MUSA with a NEW-arch model (qwen4exp/qwen3next) additionally needs
# scripts/remote/build_musa.sh — run it in cardless mode (references/PLAN.md).
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
ROOT=${DEPLOY_ROOT:-/root/autodl-tmp/qwen-deploy}
CACHE=$DIR/bin
mkdir -p "$ROOT/ollama" "$CACHE"

platform() {
    command -v mx-smi >/dev/null 2>&1 && { echo musa; return; }
    command -v mthreads-gmi >/dev/null 2>&1 && { echo musa; return; }
    lspci 2>/dev/null | grep -qi "Moore Threads" && { echo musa; return; }
    command -v nvidia-smi >/dev/null 2>&1 && { echo cuda; return; }
    [ "$(uname)" = "Darwin" ] && { echo mac; return; }
    echo cpu
}
ok_sha() { echo "$2  $1" | sha256sum -c --status >/dev/null 2>&1; }

fetch_verify() { # <asset> <upstream-url> <sha256> <cache-name> -> echoes local path
    local asset=$1 up=$2 sha=$3 cname=$4
    local f="$CACHE/$cname"
    if [ -f "$f" ] && ok_sha "$f" "$sha"; then echo "$f"; return 0; fi
    local try
    for try in "$MIRROR_BASE/$asset" "$up" "https://ghfast.top/$up"; do
        echo "[install] fetching $try" >&2
        if curl -sfL --retry 2 --max-time 1800 -o "$f.part" "$try" \
           && ok_sha "$f.part" "$sha"; then
            mv "$f.part" "$f"; echo "$f"; return 0
        fi
        rm -f "$f.part"
    done
    echo "FATAL: all sources failed sha256 ($asset)" >&2; return 1
}

P=$(platform); echo "[install] platform=$P"
MF=$DIR/manifests/$P.env
[ -f "$MF" ] || { echo "no manifest for $P ($MF)"; exit 1; }
# shellcheck disable=SC1090
. "$MF"

case "$P" in
musa)
    f=$(fetch_verify "${OLLAMA_ASSET:?}" "${OLLAMA_UPSTREAM:?}" "${OLLAMA_SHA:?}" ollama-musa.tgz)
    [ -x "$ROOT/ollama/bin/ollama" ] || { mkdir -p "$ROOT/ollama" && tar -xzf "$f" -C "$ROOT/ollama"; }
    # (ollama-musa v0.11.7 archives top-level bin/+lib/ — no strip-components)
    if [ -n "${FRPC_ASSET:-}" ]; then
        # FRPC_SHA is the hash of the bare frpc BINARY — we verify the final
        # artifact, not the intermediate tarball (upstream ships a tar.gz,
        # our release asset ships the bare binary; both converge below).
        fb="$CACHE/frpc.bin"
        if ! ok_sha "$fb" "$FRPC_SHA"; then
            got=0
            for u in "$MIRROR_BASE/$FRPC_ASSET" "$FRPC_UPSTREAM" "https://ghfast.top/$FRPC_UPSTREAM"; do
                echo "[install] fetching frpc <- $u" >&2
                curl -sfL --retry 2 --max-time 600 -o "$fb.part" "$u" || continue
                if file "$fb.part" 2>/dev/null | grep -qi gzip; then
                    tar -xzf "$fb.part" -O frp_0.61.1_linux_amd64/frpc > "$fb" 2>/dev/null || continue
                else
                    mv "$fb.part" "$fb"
                fi
                ok_sha "$fb" "$FRPC_SHA" && { got=1; break; }
            done
            rm -f "$fb.part"
            [ "$got" = 1 ] || { echo "FATAL: frpc fetch failed sha256" >&2; exit 1; }
        fi
        install -m 755 "$fb" "$ROOT/ollama/frpc"
    fi
    echo "[install] stock ollama-musa + frpc ready (OLD-arch models only)."
    echo "  New-arch model (qwen4exp/qwen3next)? Run FIRST in cardless mode:"
    echo "    bash $DIR/remote/build_musa.sh   (uploaded flat to \$ROOT/scripts/)"
    ;;
cuda|mac)
    f=$(fetch_verify "${OLLAMA_ASSET:?}" "${OLLAMA_UPSTREAM:?}" "${OLLAMA_SHA:?}" ollama-pkg)
    case "$f" in
    *.zst)
        command -v zstd >/dev/null 2>&1 || { echo "need zstd (apt install zstd / brew install zstd)"; exit 1; }
        tar --zstd -xf "$f" -C "$ROOT/ollama" ;;
    *.tgz) mkdir -p "$ROOT/ollama" && tar -xzf "$f" -C "$ROOT/ollama" ;;
    # (ollama-musa/darwin archives are bin/+lib/ or flat — never strip)
    esac
    echo "[install] ollama ($P prebuilt) ready -> $ROOT/ollama/bin/ollama"
    ;;
*)
    echo "platform '$P' has no prebuilt engine — use build_musa.sh track"; exit 1 ;;
esac
echo "[install] done. Next: bash $ROOT/scripts/serve.sh"
