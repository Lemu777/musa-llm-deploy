#!/usr/bin/env python3
"""hiksemi_fetch.py — zero-browser fetcher for Hiksemi (海康智存) share links.

Reverse-engineered protocol (verified against live share A9Y9PZ):
  1. mint:     POST https://api.hikstorage.com/gateway/api  msgType=333
               accessToken = md5("8" + "imei" + "333" + msgId + SECRET)
  2. list:     GET <proxy>/rest/1.1/share?access_token=..&action=get_list
               &path=<device-path>&mode=3&page=N&pagesize=M -> NAS {list,count,totalpage}
  3. download: same token, action=download, path=<dir>/<name>,
               drop mode/page/pagesize -> 200, resumable via HTTP Range.

Usage:
  hiksemi_fetch.py --share A9Y9PZ --pass 5807 --list
  hiksemi_fetch.py --share A9Y9PZ --pass 5807 --dest packs/ [--only REGEX] [--max-mb N]
  hiksemi_fetch.py --share A9Y9PZ --pass 5807 --pack GLM-OCR --dest packs/
  hiksemi_fetch.py ... --dest packs/ --sha256 SHA256SUMS   # verify after download
"""

import argparse
import hashlib
import json
import os
import random
import re
import string
import sys
import urllib.parse
import urllib.request
from pathlib import Path

GATEWAY = "https://api.hikstorage.com/gateway/api"
SECRET = "DCAB251E121F318EC40CA11C30346DCF"
UA = {"User-Agent": "Mozilla/5.0"}
PACKS = Path(__file__).resolve().parent / "manifests" / "packs.json"


# ---------------------------------------------------------------------------
# pure helpers (unit-tested in tests/test_hiksemi_fetch.py)
# ---------------------------------------------------------------------------

def make_access_token(msg_id, source_type="8", source_id="imei",
                      msg_type="333", secret=SECRET):
    return hashlib.md5(
        f"{source_type}{source_id}{msg_type}{msg_id}{secret}".encode()).hexdigest()


def parse_access_url(url):
    """accessUrl -> (proxy_base, params dict with decoded values)."""
    base, _, qs = url.partition("?")
    params = {k: v[0] for k, v in
              urllib.parse.parse_qs(qs, keep_blank_values=True).items()}
    return base, params


_PARAM_ORDER = ["access_token", "action", "path", "share_id", "link_mode",
                "PROXY_TARGET"]


def _qs(params):
    parts = []
    for k, v in params.items():
        safe = "" if k == "path" else ":"
        parts.append(f"{urllib.parse.quote(str(k), safe='')}="
                     f"{urllib.parse.quote(str(v), safe=safe)}")
    return "&".join(parts)


def _ordered(p):
    out = {k: p[k] for k in _PARAM_ORDER if k in p}
    out.update({k: v for k, v in p.items() if k not in out})
    return out


def build_download_url(base, params, dir_path, name):
    p = dict(params)
    p["action"] = "download"
    for k in ("mode", "page", "pagesize"):
        p.pop(k, None)
    p["path"] = f"{dir_path.rstrip('/')}/{name}"
    return f"{base}?{_qs(_ordered(p))}"


def build_list_url(base, params, dir_path, page=1, pagesize=200):
    p = dict(params)
    p.update({"action": "get_list", "path": dir_path,
              "page": page, "pagesize": pagesize})
    return f"{base}?{_qs(_ordered(p))}"


def parse_file_list(payload):
    """Normalize gateway shareFileList and NAS-native {list:[...]} shapes."""
    out = []
    if not isinstance(payload, dict):
        return out
    if isinstance(payload.get("data"), dict) and \
            payload["data"].get("shareFileList") is not None:
        entries = payload["data"]["shareFileList"]
    elif payload.get("shareFileList") is not None:
        entries = payload["shareFileList"]
    elif payload.get("list") is not None:
        entries = payload["list"]
    else:
        entries = []
    for e in entries:
        name = e.get("fileName") or e.get("name")
        if not name:
            continue
        out.append({"name": name,
                    "isdir": int(bool(e.get("isdir", e.get("isDir", 0)))),
                    "size": int(e.get("fileSize") or e.get("size") or 0)})
    return out


def verify_sha256(sumfile, root):
    """sha256sum-format file (./ prefix ok) -> (ok, missing, mismatch) relpaths."""
    ok, missing, mismatch = [], [], []
    for line in Path(sumfile).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, rel = line.split(None, 1)
        rel = rel.strip().lstrip("*")
        if rel.startswith("./"):
            rel = rel[2:]
        p = Path(root) / rel
        if not p.exists():
            missing.append(rel)
            continue
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        (ok if h.hexdigest() == digest.lower() else mismatch).append(rel)
    return ok, missing, mismatch


# ---------------------------------------------------------------------------
# network layer
# ---------------------------------------------------------------------------

def _rnd(n=36):
    return "".join(random.choices(string.ascii_letters + string.digits, k=n))


def get_json(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def mint(share_id, password, timeout=30):
    """Gateway msgType=333 -> root shareFileList (all pages)."""
    entries, page = [], 1
    while True:
        msg_id = _rnd()
        head = {"sourceType": 8, "sourceModel": "H5", "sourceVersion": "2.0",
                "sourceId": "imei", "sessionId": _rnd(), "msgId": msg_id,
                "secretVersion": 1, "msgType": 333,
                "accessToken": make_access_token(msg_id)}
        body = {"shareId": share_id, "deviceSn": None, "localAccount": None,
                "linkPassword": password, "sorted": None, "page": page,
                "pageSize": 500, "flag": 0}
        req = urllib.request.Request(
            GATEWAY, data=json.dumps({"head": head, "body": body}).encode(),
            headers={**UA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.load(r)
        if resp.get("code") != 200:
            raise RuntimeError(
                f"mint failed code={resp.get('code')} msg={resp.get('msg')} "
                f"(wrong pass? share expired?)")
        data = resp.get("data") or {}
        entries += data.get("shareFileList") or []
        if page >= int(data.get("totalPage") or 1):
            return entries
        page += 1


def _walk_dir(base, params, dirpath, top):
    page = 1
    while True:
        payload = get_json(build_list_url(base, params, dirpath, page=page))
        items = parse_file_list(payload)
        for it in items:
            rel = f"{top}/{it['name']}"
            if it["isdir"]:
                yield from _walk_dir(base, params,
                                     f"{dirpath}/{it['name']}", rel)
            else:
                yield {"rel": rel, "isdir": 0, "size": it["size"],
                       "url": build_download_url(base, params, dirpath,
                                                 it["name"])}
        if page >= int(payload.get("totalpage") or 1) or not items:
            return
        page += 1


def walk(share_id, password):
    """Yield {rel, isdir, size, url} for every file in the share."""
    root = mint(share_id, password)
    dirs = [e for e in root if int(e.get("isdir") or 0) == 1]
    base = params = None
    root_dir = ""
    if dirs:
        base, params = parse_access_url(dirs[0]["accessUrl"])
        root_dir = os.path.dirname(params.get("path", "").rstrip("/"))
    for e in root:
        name = e.get("fileName") or ""
        if int(e.get("isdir") or 0) == 1:
            dp = parse_access_url(e["accessUrl"])[1].get("path", "")
            yield from _walk_dir(base, params, dp, name)
        else:
            url = e.get("accessUrl") or \
                build_download_url(base, params, root_dir, name)
            yield {"rel": name, "isdir": 0,
                   "size": int(e.get("fileSize") or 0), "url": url}


def download(url, dest, resume=True, chunk=1 << 20):
    """Stream url -> dest with HTTP Range resume (curl -C - equivalent)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pos = dest.stat().st_size if resume and dest.exists() else 0
    headers = dict(UA)
    if pos:
        headers["Range"] = f"bytes={pos}-"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as r:
        if pos and r.status != 206:      # server ignored Range -> restart
            pos = 0
        n = 0
        with open(dest, "ab" if pos else "wb") as f:
            while True:
                b = r.read(chunk)
                if not b:
                    break
                f.write(b)
                n += len(b)
    return n


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Fetch files from a Hiksemi (海康智存) share link "
                    "without a browser.")
    ap.add_argument("--share", required=True, help="share id (share-XXXX)")
    ap.add_argument("--pass", dest="password", required=True,
                    help="extract code (提取码)")
    ap.add_argument("--dest", help="download root directory")
    ap.add_argument("--list", action="store_true",
                    help="list share tree and exit")
    ap.add_argument("--pack", help="pack id in manifests/packs.json: "
                                   "sets --only to the pack directory")
    ap.add_argument("--only", help="regex filter on relative paths")
    ap.add_argument("--max-mb", type=float, default=None,
                    help="skip files larger than this many MB")
    ap.add_argument("--sha256", help="sha256sum-format file to verify against")
    ap.add_argument("--no-resume", action="store_true")
    args = ap.parse_args(argv)

    only = args.only
    if args.pack:
        registry = json.loads(PACKS.read_text())
        pack = next((p for p in registry["packs"] if p["id"] == args.pack),
                    None)
        if not pack:
            ids = ", ".join(p["id"] for p in registry["packs"])
            sys.exit(f"unknown pack {args.pack!r}; known: {ids}")
        only = rf"^{re.escape(pack['hik_path'])}/"
        print(f"# pack {pack['id']} [{pack['category']}] engine={pack['engine']}")
        if pack.get("deploy"):
            print(f"# deploy: {pack['deploy']}")

    files, total = [], 0
    for f in walk(args.share, args.password):
        if only and not re.search(only, f["rel"]):
            continue
        files.append(f)
        total += f["size"]

    if args.list:
        for f in files:
            print(f"{_human(f['size']):>10}  {f['rel']}")
        print(f"# {len(files)} files, {_human(total)} total")
        return 0

    if not args.dest:
        ap.error("--dest is required unless --list")
    if not files:
        sys.exit("no files matched (check --only / --pack / share contents)")

    failed = []
    for f in files:
        dest = Path(args.dest) / f["rel"]
        if args.max_mb and f["size"] > args.max_mb * (1 << 20):
            print(f"SKIP (>{args.max_mb}MB) {f['rel']} {_human(f['size'])}")
            continue
        print(f"GET {_human(f['size']):>9} {f['rel']} ... ", end="", flush=True)
        try:
            n = download(f["url"], dest, resume=not args.no_resume)
            print(f"ok +{_human(n)}")
        except Exception as exc:
            print(f"FAIL {exc!r}")
            failed.append(f["rel"])

    if args.sha256:
        ok, missing, mismatch = verify_sha256(args.sha256, args.dest)
        print(f"# sha256: {len(ok)} ok, {len(missing)} missing, "
              f"{len(mismatch)} mismatch")
        for rel in missing:
            print(f"  MISSING {rel}")
        for rel in mismatch:
            print(f"  MISMATCH {rel}")
        if missing or mismatch:
            return 1
    if failed:
        print(f"# {len(failed)} failed: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
