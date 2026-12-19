#!/usr/bin/env python3
"""gh_host.py — stream Hiksemi pack files to a GitHub Release (zero-disk).

Pipeline per file (no full file ever on disk; 21G box hosts 118G):
  hiksemi stream(Range resume) -> sha256 -> ustar stream -> zstd -1 frames
  (1 frame = 1 volume = 1 release asset, < 2GiB) -> curl upload -> rm volume.

Checkpoint /workspace/.wip/gh-host/state.json survives crashes: uploaded
parts are an immutable prefix of frames, restart = frames_done * BLOCK.

Usage:
  gh_host.py --pack GLM-OCR [--dry-run]
  gh_host.py --only 'configs\\.zip|tokenizer\\.json' [--release packs]
Env: GH_TOKEN required (upload). TOKEN/GH env otherwise read from git remote.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gh_tar  # noqa: E402
from hiksemi_fetch import UA, walk  # noqa: E402

REPO = "Lemu777/musa-llm-deploy"
DEFAULT_RELEASE = "packs"          # release tag hosting all pack assets
STATE_DIR = Path(os.environ.get("GH_HOST_STATE", "/workspace/.wip/gh-host"))


def _state_file():
    return STATE_DIR / "state.json"


def _log_file():
    return STATE_DIR / "progress.log"
CHUNK = 4 << 20                    # 4M download/read chunks
RETRIES = 4


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(_log_file(), "a") as f:
        f.write(line + "\n")


# ---------------------------------------------------------------------------
# checkpoint
# ---------------------------------------------------------------------------

def load_state():
    p = _state_file()
    if p.exists():
        return json.loads(p.read_text())
    return {"files": {}}


def save_state(st):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _state_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(_state_file())


def file_state(st, pack, rel, size):
    key = f"{pack}/{rel}"
    fs = st["files"].get(key)
    if fs is None or fs.get("size") != size:
        fs = {"size": size, "frames": gh_tar.n_frames(size), "done": False,
              "offset": 0, "sha256": None, "parts": [], "urls": {}}
        st["files"][key] = fs
    return fs


# ---------------------------------------------------------------------------
# GitHub API
# ---------------------------------------------------------------------------

def gh_request(url, token=None, method="GET", data=None, ctype=None):
    hdr = {**UA}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    if ctype:
        hdr["Content-Type"] = ctype
    req = urllib.request.Request(url, method=method, data=data, headers=hdr)
    with urllib.request.urlopen(req, timeout=120) as r:
        body = r.read()
    return json.loads(body) if body else {}


HF_MIRROR = "https://hf-mirror.com"


def hf_items(repo, rev="main", pat=None):
    """List a Hugging Face repo (via hf-mirror) as stream items.
    Anonymous access; sizes come from the API blobs=true listing."""
    d = gh_request(f"{HF_MIRROR}/api/models/{repo}?blobs=true")
    items = []
    for s in d.get("siblings", []):
        rel = s["rfilename"]
        if rel == ".gitattributes" or (pat is not None and not pat.search(rel)):
            continue
        size = s.get("size")
        if size is None:
            raise SystemExit(f"hf: no size for {rel} (repo listing needs blobs)")
        items.append({"rel": rel, "size": size,
                      "url": f"{HF_MIRROR}/{repo}/resolve/{rev}/"
                             f"{urllib.parse.quote(rel)}"})
    return items


def list_assets(tag, token):
    """Page through the release's assets endpoint. (The tags/{tag} endpoint
    ignores page/per_page and returns the same array every time, so asset
    counts >=100 would loop forever.)"""
    rid = release_id(tag, token)
    names, page = set(), 1
    while True:
        url = (f"https://api.github.com/repos/{REPO}/releases/{rid}/assets"
               f"?per_page=100&page={page}")
        assets = gh_request(url, token)
        if not isinstance(assets, list) or not assets:
            return names
        names |= {a["name"] for a in assets}
        if len(assets) < 100:
            return names
        page += 1


def release_id(tag, token):
    rel = gh_request(f"https://api.github.com/repos/{REPO}/releases/tags/{tag}",
                     token)
    if "id" not in rel:
        raise SystemExit(f"release '{tag}' not found — create it first")
    return rel["id"]


def upload_asset(rid, name, path, token):
    """Upload one volume via curl (streams from disk, no RAM copy).
    Returns True if new, False if already existed (422)."""
    url = (f"https://uploads.github.com/repos/{REPO}/releases/{rid}"
           f"/assets?name={urllib.parse.quote(name)}")
    for attempt in range(1, RETRIES + 1):
        out = subprocess.run(
            ["curl", "-sS", "-X", "POST", url,
             "-H", f"Authorization: Bearer {token}",
             "-H", "Content-Type: application/octet-stream",
             "--upload-file", str(path), "-o", "/dev/null",
             "-w", "%{http_code}", "--max-time", "7200"],
            capture_output=True, text=True)
        code = out.stdout.strip()
        if code == "201":
            return True
        if code == "422":                          # already_exists
            return False
        if code in ("401", "403"):
            raise RuntimeError(f"upload auth failed ({code}); check GH_TOKEN")
        log(f"  upload {name} http {code or '?'} {out.stderr.strip()[:120]} "
            f"(try {attempt}/{RETRIES})")
        time.sleep(min(60, 5 * attempt))
    raise RuntimeError(f"upload failed after {RETRIES} tries: {name}")


# ---------------------------------------------------------------------------
# per-file pipeline
# ---------------------------------------------------------------------------

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


PAR_WORKERS = int(os.environ.get("GH_HOST_WORKERS", "8"))
PAR_SUB = 8 << 20                  # sub-range size per parallel request
PAR_WINDOW = 2 * PAR_WORKERS       # bounded in-flight futures


def _fetch_range(url, a, b):
    """Fetch bytes [a, b] (inclusive) in one HTTP range request."""
    req = urllib.request.Request(url, headers={
        **UA, "Range": f"bytes={a}-{b}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        chunks = []
        while True:
            c = r.read(1 << 20)
            if not c:
                break
            chunks.append(c)
    out = b"".join(chunks)
    want = b - a + 1
    if len(out) != want:
        raise IOError(f"short range {a}-{b}: got {len(out)}/{want}")
    return out


def _parallel_range(url, start, end):
    """Yield bytes of [start, end] in order, fetched over parallel range
    connections (single hf-mirror connections are erratic: 0.1-2MB/s)."""
    from concurrent.futures import ThreadPoolExecutor
    total = end - start + 1
    n = (total + PAR_SUB - 1) // PAR_SUB

    def fetch(i):
        a = start + i * PAR_SUB
        b = min(end, a + PAR_SUB - 1)
        last = None
        for attempt in range(4):
            try:
                return _fetch_range(url, a, b)
            except Exception as e:          # truncated/429/connection drop
                last = e
                time.sleep(2 * (attempt + 1))
        raise last

    with ThreadPoolExecutor(max_workers=PAR_WORKERS) as ex:
        futs = {}
        i = 0
        while i < min(n, PAR_WINDOW):
            futs[i] = ex.submit(fetch, i)
            i += 1
        for k in range(n):
            yield futs.pop(k).result()
            if i < n:
                futs[i] = ex.submit(fetch, i)
                i += 1


def _frame_source(size, offset, url):
    """Yield (kind, bytes) from tar-stream `offset` (block-aligned) to end:
    ('data', b) for source-file bytes, ('tail', zeros) for pad+EOF."""
    fpos = gh_tar.file_pos_at(offset)
    got = 0
    if fpos < size:
        if size - fpos > PAR_SUB * 2 and PAR_WORKERS > 1:
            for b in _parallel_range(url, fpos, size - 1):
                got += len(b)
                yield "data", b
        else:
            req = urllib.request.Request(url, headers={
                **UA, **({"Range": f"bytes={fpos}-"} if fpos else {})})
            with urllib.request.urlopen(req, timeout=300) as r:
                while True:
                    b = r.read(CHUNK)
                    if not b:
                        break
                    got += len(b)
                    yield "data", b
        want = size - fpos
        if got != want:
            raise IOError(f"short read {got}/{want} (share url expired?)")
    yield "tail", b"\0" * ((-size % 512) + gh_tar.TAR_EOF)


def process_file(pack, rel, size, url, fs, st, rid, token, dry=False):
    base = gh_tar.flat_name(pack, rel)
    nframes = gh_tar.n_frames(size)
    L = gh_tar.stream_len(size)
    vol_dir = STATE_DIR / "vol"
    assets = set(st.get("assets", []))
    if fs.get("done") or f"{base}.sha256" in assets:
        fs["done"] = True
        log(f"  {rel} skip (already hosted)")
        return "done"
    done_parts = len(fs["parts"])
    if dry:
        log(f"  DRY {rel} {gh_tar.file_pos_at(fs['offset'])}/{size}B "
            f"parts {done_parts}/{nframes}")
        return "dry"
    resumed = done_parts > 0 or fs["offset"] > 0
    raw_h = None if resumed else hashlib.sha256()
    vol_dir.mkdir(parents=True, exist_ok=True)
    for k in range(done_parts, nframes):
        start = k * gh_tar.BLOCK
        flen = min(gh_tar.BLOCK, L - start)
        pname = f"{base}.part-{k:02d}"
        vol = vol_dir / pname
        fpos = gh_tar.file_pos_at(start)
        fh = open(vol, "wb")
        z = subprocess.Popen(["zstd", "-1", "-q"], stdin=subprocess.PIPE,
                             stdout=fh)
        w = z.stdin
        fed = 0
        if k == 0:
            w.write(gh_tar.tar_header(rel, size))
            fed = gh_tar.TAR_HDR
        quota = flen - fed
        for kind, b in _frame_source(size, start, url):
            if quota <= 0:
                break
            piece = b[:quota]
            w.write(piece)
            if kind == "data" and raw_h is not None:
                raw_h.update(piece)
            fed += len(piece)
            quota -= len(piece)
        if fed != flen:
            z.kill()
            fh.close()
            raise IOError(f"frame {k}: wrote {fed}/{flen}")
        w.close()
        rc = z.wait()
        fh.close()
        if rc != 0:
            raise IOError(f"zstd rc={rc} frame {k}")
        vsize, vsha = vol.stat().st_size, sha256_file(vol)
        ok = upload_asset(rid, pname, vol, token)
        fs["parts"].append({"name": pname, "sha256": vsha, "size": vsize})
        fs["offset"] = start + flen
        save_state(st)
        vol.unlink()
        log(f"  {rel} part {k + 1}/{nframes} {vsize}B {'new' if ok else 'exists'}")
    if raw_h is not None:
        fs["sha256"] = raw_h.hexdigest()
    lines = "".join(f"{p['sha256']}  {p['name']}\n" for p in fs["parts"])
    tmp = vol_dir / f"{base}.sha256"
    tmp.write_text(lines)
    upload_asset(rid, f"{base}.sha256", tmp, token)
    tmp.unlink()
    fs["done"] = True
    save_state(st)
    log(f"  {rel} DONE ({nframes} parts, sha256 {fs['sha256'] or 'partial'})")
    return "uploaded"


def refresh_url(st, pack, hik, share_id, password):
    """Re-walk the share to mint fresh URLs; update cached urls for pack."""
    for it in walk(share_id, password):
        rel = it["rel"]
        if hik and rel.startswith(hik + "/"):
            rel = rel[len(hik) + 1:]
        elif hik:
            continue
        fs = st["files"].get(f"{pack}/{rel}")
        if fs is not None:
            fs.setdefault("urls", {})[rel] = it["url"]
    save_state(st)


def load_pack(pack_id):
    mf = Path(__file__).resolve().parent / "manifests" / "packs.json"
    data = json.loads(mf.read_text())
    for p in data["packs"]:
        if p["id"] == pack_id:
            return p
    raise SystemExit(f"unknown pack id: {pack_id}")


def update_manifest(pack, tag):
    mf = Path(__file__).resolve().parent / "manifests" / "packs.json"
    data = json.loads(mf.read_text())
    for p in data["packs"]:
        if p["id"] == pack:
            p["gh"] = {"tag": tag, "prefix": f"{pack}__"}
    mf.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--share", default="A9Y9PZ")
    ap.add_argument("--pass", dest="password", default="5807")
    ap.add_argument("--pack", help="pack id from manifests/packs.json")
    ap.add_argument("--only", help="regex on full share relpath")
    ap.add_argument("--hf-repo",
                    help="host a Hugging Face repo (via hf-mirror) instead "
                         "of the Hiksemi share, e.g. owner/repo")
    ap.add_argument("--hf-rev", default="main")
    ap.add_argument("--release", default=DEFAULT_RELEASE)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--manifest", action="store_true",
                    help="stamp pack with gh:{tag,prefix} afterwards")
    a = ap.parse_args(argv)

    token = os.environ.get("GH_TOKEN", "")
    if not token and not a.dry_run:
        raise SystemExit("GH_TOKEN env required")
    if not a.pack and not a.only:
        raise SystemExit("need --pack ID and/or --only REGEX")
    import re as _re
    pat = _re.compile(a.only) if a.only else None
    if a.hf_repo:
        items = hf_items(a.hf_repo, a.hf_rev, pat)
        hik = None
    else:
        hik = load_pack(a.pack).get("hik_path") if a.pack else None
        items = [it for it in walk(a.share, a.password)
                 if (hik is None or it["rel"].startswith(hik + "/"))
                 and (pat is None or pat.search(it["rel"]))]
    if hik:
        for it in items:
            it["rel"] = it["rel"][len(hik) + 1:]
    items.sort(key=lambda x: x["size"])
    pack = a.pack or ""
    log(f"plan: {len(items)} files, "
        f"{sum(i['size'] for i in items) / 1e9:.2f} GB, release={a.release}")
    st = load_state()
    rid = None
    if not a.dry_run:
        rid = release_id(a.release, token)
        st["assets"] = sorted(list_assets(a.release, token))
    for it in items:
        fs = file_state(st, pack, it["rel"], it["size"])
        fs.setdefault("urls", {})[it["rel"]] = it["url"]
    save_state(st)
    for it in items:
        fs = st["files"][f"{pack}/{it['rel']}"]
        url = fs["urls"].get(it["rel"], it["url"])
        for attempt in range(RETRIES):
            try:
                process_file(pack, it["rel"], it["size"], url, fs, st,
                             rid, token, dry=a.dry_run)
                break
            except Exception as e:
                log(f"  {it['rel']} attempt {attempt + 1}: {e}")
                if attempt == RETRIES - 1:
                    raise
                if not a.hf_repo:
                    refresh_url(st, pack, hik, a.share, a.password)
                    url = fs["urls"].get(it["rel"], url)
    if a.manifest and a.pack:
        update_manifest(a.pack, a.release)
        log(f"manifest stamped: {a.pack}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

