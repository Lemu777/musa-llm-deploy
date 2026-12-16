#!/usr/bin/env bash
# pack_setup.sh — configure any hosted model pack on this machine (v4.2).
# Downloads volumes from the GitHub Release, verifies sha256, rejoins and
# extracts via pack_assets.sh, then prints the launch/config template.
#
# Usage:
#   pack_setup.sh <pack-id> [dest]        # default dest: ./packs/<pack-id>
#   pack_setup.sh --list                  # show all pack ids
set -euo pipefail

REPO="Lemu777/musa-llm-deploy"
TAG="packs"
HERE="$(cd "$(dirname "$0")" && pwd)"

if [ "${1:-}" = "--list" ]; then
    python3 - "$HERE/manifests/packs.json" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
for p in d["packs"]:
    print(f"{p['id']:<14} {p['category']:<9} {p['engine']}")
EOF
    exit 0
fi

[ -n "${1:-}" ] || { grep '^#' "$0" | head -10; exit 2; }
PACK="$1"; DEST="${2:-./packs/$PACK}"

# ---- resolve assets for this pack from the release ----------------------
# Prefer API when GH_TOKEN set; fall back to the expanded_assets HTML page
# (anonymous, no API rate limit).
NAMES="$(python3 - "$PACK" "$REPO" "$TAG" <<'EOF'
import json, os, re, sys, urllib.request
pack, repo, tag = sys.argv[1:4]
tok = os.environ.get("GH_TOKEN", "")
names = []
if tok:
    url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}?per_page=100"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
    try:
        rel = json.load(urllib.request.urlopen(req, timeout=60))
        names = [a["name"] for a in rel.get("assets", [])]
    except Exception as e:
        print(f"api failed ({e}); falling back to html", file=sys.stderr)
if not names:
    url = f"https://github.com/{repo}/releases/expanded_assets/{tag}"
    html = urllib.request.urlopen(urllib.request.Request(url), timeout=60).read().decode()
    names = re.findall(rf"releases/download/{tag}/([^\"?#]+)", html)
pre = pack + "__"
print("\n".join(n for n in names if n.startswith(pre)))
EOF
)"
[ -n "$NAMES" ] || { echo "no assets for pack '$PACK' under tag $TAG"; exit 1; }

# ---- download all volumes + sha manifests --------------------------------
mkdir -p "$DEST/.parts"
cd "$DEST/.parts"
BASES="$(echo "$NAMES" | sed -E 's/\.part-[0-9]+$//; s/\.sha256$//' | sort -u)"
echo "$NAMES" | while read -r n; do
    [ -f "$n" ] || { echo "fetch $n"; curl -sSL --retry 3 -o "$n" \
        "https://github.com/$REPO/releases/download/$TAG/$n"; }
done

# ---- verify + rejoin + extract (pack_assets.sh join) ---------------------
echo "$BASES" | while read -r b; do
    echo "== rejoin $b"
    bash "$HERE/pack_assets.sh" join "$b" "$DEST"
done
cd /
rm -rf "$DEST/.parts"

# ---- print per-model config template -------------------------------------
python3 - "$HERE/manifests/packs.json" "$PACK" "$DEST" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1])); pack, dest = sys.argv[2], sys.argv[3]
p = next(x for x in d["packs"] if x["id"] == pack)
print(f"\n=== {pack} [{p['category']}] — {p['engine']}")
print(f"files -> {dest}/")
for f in p["files"]:
    print(f"  {f['name']:<58} {f['size']:>9}")
print(f"deploy: {p['deploy']}")
print(f"license: {p['license']}")
gg = [f["name"] for f in p["files"] if f["name"].endswith(".gguf")]
big = gg[0] if gg else ""
if p["category"] == "llm" and big:
    extra = ("-c 16384 -np 2" if "Jev" in pack else "-c 32768")
    print(f"\nlaunch:\n  llama-server -m {dest}/{big} -ngl 999 {extra} --port 8080")
elif p["category"] == "ocr":
    print(f"\nlaunch:\n  vllm serve {dest} --port 8000      # or: ollama create + run")
elif p["category"] == "image" and "ComfyUI" in p["engine"]:
    print(f"\nlaunch:\n  copy weights into ComfyUI/models/{'unet' if 'safetensors' in str(p['files']) else 'diffusers'}; restart ComfyUI")
elif big:
    te = [f["name"] for f in p["files"] if "TextEncoder" in f["name"]]
    vae = [f["name"] for f in p["files"] if "video_vae" in f["name"]]
    avae = [f["name"] for f in p["files"] if "audio_vae" in f["name"]]
    if p["category"] == "video" and te and vae:
        print(f"\nlaunch:\n  sd-cli --mode vid_gen --diffusion-model {dest}/{big} \\")
        print(f"      --llm {dest}/{te[0]} --vae {dest}/{vae[0]} --audio-vae {dest}/{avae[0]} \\")
        print("      --diffusion-fa --backend te=cpu   # 640x384 25f 4steps CFG1")
    elif p["category"] == "image":
        print(f"\nlaunch:\n  sd-cli -m {dest}/{big} --cfg-scale 1 --steps 8")
print()
EOF
echo "pack '$PACK' ready -> $DEST"
