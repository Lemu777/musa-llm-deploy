#!/usr/bin/env bash
# pack_assets.sh — GitHub-hosted asset packing (v4 capability).
# Weights / runtimes / prebuilt binaries >100MB cannot live in git; this packs
# + splits (2G volumes) + sha256 manifest for a GitHub Release. Users rejoin
# with the printed command (cat volumes, verify sha256, extract).
#
# Usage:
#   pack_assets.sh pack <dir-or-file> <out-prefix>   # -> .part-NN volumes + .sha256
#   pack_assets.sh join <prefix.tar.zst> <dest-dir>  # verify + rejoin + extract
set -euo pipefail

PART=$((2 << 30))   # 2G volumes (GitHub release asset cap)

pack() {
    local src="$1" prefix="$2"
    [ -e "$src" ] || { echo "no such path: $src"; exit 1; }
    local dir base
    dir=$(dirname "$prefix"); base=$(basename "$prefix")
    mkdir -p "$dir"; cd "$dir"
    local tarball="${base}.tar.zst"
    if command -v zstd >/dev/null 2>&1; then
        tar -cf - -C "$(dirname "$(readlink -f "$src")")" \
            "$(basename "$(readlink -f "$src")")" | zstd -T0 -3 > "$tarball"
    else
        tarball="${base}.tar.gz"
        tar -czf "$tarball" -C "$(dirname "$(readlink -f "$src")")" \
            "$(basename "$(readlink -f "$src")")"
    fi
    split -b "$PART" -d "$tarball" "${tarball}.part-"
    rm -f "$tarball"
    sha256sum "${tarball}".part-* > "${tarball}.sha256"
    cat "${tarball}.sha256"
    echo "-- rejoin on any machine:"
    echo "  bash pack_assets.sh join $dir/$tarball <dest-dir>"
}

join() {
    local prefix="$1" dest="$2"
    mkdir -p "$dest"
    local dir base
    dir=$(cd "$(dirname "$prefix")" && pwd); base=$(basename "$prefix")
    (cd "$dir" && sha256sum -c "${base}.sha256" --quiet)
    cat "$dir/${base}".part-* > "$dest/$base"
    case "$base" in
        *.tar.zst) zstd -dc "$dest/$base" | tar -xf - -C "$dest";;
        *.tar.gz)  tar -xzf "$dest/$base" -C "$dest";;
        *) echo "unknown archive: $base"; exit 1;;
    esac
    rm -f "$dest/$base"
    echo "joined -> $dest"
}

case "${1:-}" in
    pack) shift; pack "$@";;
    join) shift; join "$@";;
    *) grep '^#' "$0" | head -12; exit 2;;
esac
