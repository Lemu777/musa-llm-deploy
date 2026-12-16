"""hiksemi_fetch unit tests: signature formula, URL assembly (golden vs the
live-verified fetch_small.sh URL), list-shape parsing, sha256 verify, walk
pagination (network monkeypatched), packs.json registry invariants."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "hiksemi_fetch", ROOT / "scripts" / "hiksemi_fetch.py")
hf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hf)

# captured from the live share (mint_test.py replay, code=200)
KNOWN_MSG_ID = "dogwSJfUb4XQMiFjmZ3Y2XCEoUAn2Gp3Pj0A"
KNOWN_TOKEN = "37c8c40a8b4d9bccd889ee84f212ca39"

DIR_URL = ("https://103255203199-proxy.hiksemi.cn:8019/rest/1.1/share"
           "?access_token=2d874fd093bc07f7a4ccf4d8e4f8affb:1797391163"
           "&action=get_list"
           "&path=%2Fdrives%2Fdisk_a1%2FUsers%2Fadmin%2F%E6%A8%A1%E5%9E%8B"
           "%E8%AE%AD%E7%BB%83%2F%E5%8E%BB%E9%99%90%E5%88%B6%E6%A8%A1%E5%9E%8B"
           "%E5%82%A8%E5%A4%87%2FGLM-OCR&mode=3&page=1&pagesize=30"
           "&share_id=A9Y9PZ&link_mode=1&PROXY_TARGET=HS0150200")
# byte-for-byte URL that successfully downloaded tokenizer.json (fetch_small.sh)
GOLDEN_DL = ("https://103255203199-proxy.hiksemi.cn:8019/rest/1.1/share"
             "?access_token=2d874fd093bc07f7a4ccf4d8e4f8affb:1797391163"
             "&action=download"
             "&path=%2Fdrives%2Fdisk_a1%2FUsers%2Fadmin%2F%E6%A8%A1%E5%9E%8B"
             "%E8%AE%AD%E7%BB%83%2F%E5%8E%BB%E9%99%90%E5%88%B6%E6%A8%A1%E5%9E%8B"
             "%E5%82%A8%E5%A4%87%2FGLM-OCR%2Ftokenizer.json"
             "&share_id=A9Y9PZ&link_mode=1&PROXY_TARGET=HS0150200")


def test_access_token_known_sample():
    assert hf.make_access_token(KNOWN_MSG_ID) == KNOWN_TOKEN


def test_access_token_fields_are_positional():
    # "8" + "imei" + "333" + msgId + SECRET — swapping any field changes hash
    assert hf.make_access_token("x", source_type="9") != \
        hf.make_access_token("x")


def test_parse_access_url():
    base, params = hf.parse_access_url(DIR_URL)
    assert base == "https://103255203199-proxy.hiksemi.cn:8019/rest/1.1/share"
    assert params["action"] == "get_list"
    assert params["path"].endswith("/GLM-OCR")
    assert params["access_token"] == "2d874fd093bc07f7a4ccf4d8e4f8affb:1797391163"
    assert params["pagesize"] == "30"


def test_build_download_url_golden():
    base, params = hf.parse_access_url(DIR_URL)
    dir_path = params["path"]
    url = hf.build_download_url(base, params, dir_path, "tokenizer.json")
    assert url == GOLDEN_DL


def test_build_list_url_pagination():
    base, params = hf.parse_access_url(DIR_URL)
    url = hf.build_list_url(base, params, params["path"], page=2, pagesize=200)
    assert "action=get_list" in url and "page=2" in url \
        and "pagesize=200" in url and "mode=3" in url


def test_parse_file_list_gateway_shape():
    p = {"code": 200, "data": {"shareFileList": [
        {"fileName": "a.gguf", "isdir": 0, "fileSize": 10},
        {"fileName": "d", "isdir": 1, "fileSize": 0}]}}
    items = hf.parse_file_list(p)
    assert items == [{"name": "a.gguf", "isdir": 0, "size": 10},
                     {"name": "d", "isdir": 1, "size": 0}]


def test_parse_file_list_nas_shape():
    p = {"list": [{"name": "x", "isdir": False, "size": 5},
                  {"name": "y", "isdir": True, "size": 0}],
         "count": 2, "totalpage": 1}
    assert hf.parse_file_list(p) == [{"name": "x", "isdir": 0, "size": 5},
                                     {"name": "y", "isdir": 1, "size": 0}]


def test_parse_file_list_garbage():
    assert hf.parse_file_list(None) == []
    assert hf.parse_file_list({"code": 509, "msg": "wrong pass"}) == []
    assert hf.parse_file_list({"list": [{"n": "no-name-field"}]}) == []


def test_verify_sha256(tmp_path):
    root = tmp_path / "packs"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "ok.txt").write_bytes(b"hello")
    (root / "sub" / "bad.txt").write_bytes(b"world")
    good = __import__("hashlib").sha256(b"hello").hexdigest()
    sumfile = tmp_path / "SHA256SUMS"
    sumfile.write_text(f"{good}  ./sub/ok.txt\n"
                       f"{'0' * 64}  ./sub/bad.txt\n"
                       f"{'1' * 64}  ./sub/gone.txt\n")
    ok, missing, mismatch = hf.verify_sha256(sumfile, root)
    assert ok == ["sub/ok.txt"] and missing == ["sub/gone.txt"] \
        and mismatch == ["sub/bad.txt"]


def _fake_walk_env(monkeypatch):
    """mint -> root (1 file + 1 dir); get_list -> NAS pages incl. page 2."""
    dir_url = DIR_URL
    root = [{"fileName": "SHA256SUMS", "isdir": 0, "fileSize": 1021,
             "accessUrl": DIR_URL},
            {"fileName": "GLM-OCR", "isdir": 1, "fileSize": 0,
             "accessUrl": dir_url}]
    calls = []

    def fake_get_json(url):
        calls.append(url)
        base, params = hf.parse_access_url(url)
        page = int(params.get("page", "1"))
        sub = params["path"].endswith("GLM-OCR")
        if sub:
            items = ([{"name": "model.safetensors", "isdir": 0, "size": 5}]
                     if page == 1 else
                     [{"name": "tokenizer.json", "isdir": 0, "size": 7}])
            return {"list": items, "totalpage": 2}
        return {"list": [], "totalpage": 1}

    monkeypatch.setattr(hf, "mint", lambda s, p: root)
    monkeypatch.setattr(hf, "get_json", fake_get_json)
    return calls


def test_walk_pagination_and_urls(monkeypatch):
    calls = _fake_walk_env(monkeypatch)
    files = list(hf.walk("A9Y9PZ", "5807"))
    rels = [f["rel"] for f in files]
    assert rels == ["SHA256SUMS", "GLM-OCR/model.safetensors",
                    "GLM-OCR/tokenizer.json"]
    assert sum("page=2" in c for c in calls) == 1          # one paged dir
    tok = files[2]
    assert "%2FGLM-OCR%2Ftokenizer.json" in tok["url"] \
        and tok["url"].endswith("&link_mode=1&PROXY_TARGET=HS0150200")
    assert "action=download" in tok["url"] and "pagesize" not in tok["url"]
    assert files[0]["size"] == 1021


def test_packs_registry():
    reg = json.loads((ROOT / "scripts" / "manifests" / "packs.json").read_text())
    packs = reg["packs"]
    assert len(packs) >= 12
    cats = {"llm", "ocr", "tts", "image", "video", "music", "detection"}
    for p in packs:
        assert p["category"] in cats, p["id"]
        for key in ("id", "hik_path", "engine", "files", "deploy"):
            assert p.get(key) not in (None, "", []), (p["id"], key)
        assert isinstance(p["files"], list) and p["files"]
    llm = [p for p in packs if p["category"] == "llm"]
    assert llm and all(
        any(f["name"].endswith(".gguf") for f in p["files"]) for p in llm)
    by_id = {p["id"]: p for p in packs}
    assert by_id["Qwen4-MoE"]["hik_path"] == "Qwen4-MoE"
    assert by_id["AIGC-Detect"]["hik_path"] == "AIGC检测"
    assert "weights-only" in by_id["WeMM-Video"]["deploy"]
    assert reg["share"]["share_id"] == "A9Y9PZ"
