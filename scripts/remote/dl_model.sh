#!/usr/bin/env bash
# dl_model.sh <url> <output-file> [parts] — resumable N-way chunked download.
# Each chunk retries independently and resumes from its own byte offset, so a
# killed download continues where it stopped. Parts live beside the output as
# "<output>.parts/part.NN" and are removed only after the assembled file
# matches the server-side Content-Length.
set -uo pipefail

URL="$1"; OUT="$2"; PARTS="${3:-16}"
[ -n "$URL" ] && [ -n "$OUT" ] || { echo "usage: dl_model.sh <url> <out> [parts]"; exit 1; }

tmp="${OUT}.parts"
mkdir -p "$tmp"

total=$(curl -sIL --max-time 30 "$URL" | tr -d '\r' \
        | awk 'BEGIN{IGNORECASE=1} /^content-length/{print $2}' | tail -1)
if [ -z "${total:-}" ] || [ "$total" -le 0 ] 2>/dev/null; then
    echo "[dl] no content-length, falling back to single-stream"
    PARTS=1; total=0
fi

if [ "$total" -gt 0 ] && [ -f "$OUT" ] && [ "$(stat -c%s "$OUT")" = "$total" ]; then
    echo "[dl] already complete: $OUT"
    rm -rf "$tmp"; exit 0
fi

if [ "$PARTS" -gt 1 ]; then
    chunk=$(( (total + PARTS - 1) / PARTS ))
else
    chunk=0; total=-1   # unknown size: single append loop
fi

dl_part() { # $1=idx $2=start $3=end
    local i="$1" start="$2" end="$3" part want have tries=0
    part=$(printf "%s/part.%02d" "$tmp" "$i")
    want=$(( end - start + 1 ))
    while :; do
        have=$(stat -c%s "$part" 2>/dev/null || echo 0)
        [ "$have" -ge "$want" ] && return 0
        [ "$have" -gt "$want" ] && truncate -s "$want" "$part"
        tries=$((tries+1)); [ "$tries" -gt 40 ] && return 1
        curl -sfL --retry 5 --retry-delay 3 --speed-limit 10240 --speed-time 60 \
             -r "$((start+have))-$end" -o - "$URL" >> "$part" || sleep 5
    done
}

dl_single() { # unknown total size: stream with curl's own resume
    while :; do
        curl -fL --retry 10 --retry-delay 3 -C - -o "$OUT.single" "$URL" && break
        sleep 5
    done
    mv -f "$OUT.single" "$OUT"
    echo "[dl] done: $OUT ($(stat -c%s "$OUT") bytes)"
    exit 0
}
[ "$PARTS" -eq 1 ] && dl_single

pids=()
for i in $(seq 0 $((PARTS-1))); do
    start=$(( i * chunk ))
    end=$(( start + chunk - 1 )); [ "$end" -ge "$total" ] && end=$(( total - 1 ))
    dl_part "$i" "$start" "$end" &
    pids+=($!)
done
fail=0
for p in "${pids[@]}"; do wait "$p" || fail=1; done
[ "$fail" -eq 0 ] || { echo "[dl] some parts failed"; exit 1; }

cat $(printf "%s/part.%02d " "$tmp" $(seq 0 $((PARTS-1)))) > "$OUT"
if [ "$(stat -c%s "$OUT")" != "$total" ]; then
    echo "[dl] size mismatch after assembly"; exit 1
fi
rm -rf "$tmp"
echo "[dl] done: $OUT ($total bytes)"
