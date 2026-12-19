"""gh_tar / gh_host unit tests: tar-stream determinism, volume rejoin,
flat asset names, checkpoint resume. Network and uploads monkeypatched."""
import importlib.util
import io
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gt = _load("gh_tar")
gh = _load("gh_host")
gt = gh.gh_tar          # same module instance gh_host uses (BLOCK patching)


# ---------------------------------------------------------------- gh_tar ---

def test_flat_unflat_roundtrip():
    for pack, rel in [("GLM-OCR", "model.safetensors"),
                      ("Qwen-TTS", "speech_tokenizer/model.safetensors"),
                      ("MiniMaxH3", "SHA256SUMS")]:
        a = gt.flat_name(pack, rel)
        assert gt.unflat_name(pack, a) == rel
        assert "/" not in a
    assert gt.unflat_name("GLM-OCR", "Other__x.tar.zst") is None


def test_tar_header_roundtrip():
    hdr = gt.tar_header("deep/dir/model.bin", 1000, mtime=1700000000)
    assert len(hdr) == 512
    with tarfile.open(fileobj=io.BytesIO(hdr), mode="r") as tf:
        m = tf.next()
        assert m.name == "deep/dir/model.bin" and m.size == 1000
    assert gt.tar_header("a.bin", 1) == gt.tar_header("a.bin", 1)  # deterministic


def test_stream_math():
    assert gt.stream_len(0) == gt.TAR_HDR + gt.TAR_EOF
    assert gt.stream_len(512) == gt.TAR_HDR + 512 + gt.TAR_EOF
    assert gt.n_frames(1) == 1
    old = gt.BLOCK
    try:
        gt.BLOCK = 100
        assert gt.n_frames(250) == (gt.stream_len(250) + 99) // 100
        assert gt.n_frames(1) == (gt.stream_len(1) + 99) // 100
        assert gt.n_frames(0) == (gt.stream_len(0) + 99) // 100
    finally:
        gt.BLOCK = old


def test_emit_tail_resume():
    data = bytes(range(256)) * 4              # 1024B
    size = len(data)
    full = gt.tar_header("f.bin", size) + data + gt.pad_for(size) + b"\0" * 1024
    for off in (0, gt.TAR_HDR, gt.TAR_HDR + 700, gt.TAR_HDR + size):
        if off == 0:
            body = b"".join(gt.emit_tail(iter([data]), size, gt.TAR_HDR))
            out = gt.tar_header("f.bin", size) + body
        else:
            fpos = gt.file_pos_at(off)
            chunks = [data[fpos:]] if fpos < size else []
            out = b"".join(gt.emit_tail(iter(chunks), size, off))
        assert out == full[off:], f"offset {off}"


# ---------------------------------------------------- pipeline rejoin ------

def _run_pipeline(data, rel, monkeypatch, tmp_path, fail_after=None):
    """Drive gh_host.process_file with tiny BLOCK + stubbed upload/net."""
    gt.BLOCK = 4096
    monkeypatch.setattr(gh, "STATE_DIR", tmp_path)
    st = gh.load_state()
    fs = gh.file_state(st, "P", rel, len(data))
    uploads = []
    real_upload = gh.upload_asset

    def fake_upload(rid, name, path, token):
        uploads.append((name, Path(path).read_bytes()))
        return True

    monkeypatch.setattr(gh, "upload_asset", fake_upload)

    def fake_frame_source(size, offset, url):
        fpos = gt.file_pos_at(offset)
        if fpos < size:
            yield "data", data[fpos:]
        yield "tail", b"\0" * ((-size % 512) + gt.TAR_EOF)

    monkeypatch.setattr(gh, "_frame_source", fake_frame_source)
    calls = {"n": 0}

    def guarded(*a, **k):
        if fail_after is not None and calls["n"] >= fail_after:
            raise IOError("simulated crash")
        calls["n"] += 1
        return fake_upload(*a, **k)

    if fail_after is not None:
        monkeypatch.setattr(gh, "upload_asset", guarded)
        with pytest.raises(IOError):
            gh.process_file("P", rel, len(data), "url", fs, st, 1, "t")
        monkeypatch.setattr(gh, "upload_asset", fake_upload)
        gh.process_file("P", rel, len(data), "url", fs, st, 1, "t")
    else:
        gh.process_file("P", rel, len(data), "url", fs, st, 1, "t")
    return st, fs, uploads


@pytest.mark.parametrize("size", [0, 1, 5000, 4096 * 3 + 7])
def test_full_pipeline_rejoin(size, monkeypatch, tmp_path):
    data = (b"\xde\xad\xbe\xef" * ((size // 4) + 1))[:size]
    rel = "sub/model.bin"
    st, fs, uploads = _run_pipeline(data, rel, monkeypatch, tmp_path)
    assert fs["done"] and fs["sha256"]
    import hashlib
    assert fs["sha256"] == hashlib.sha256(data).hexdigest()
    parts = sorted(n for n, _ in uploads if ".part-" in n)
    blob = b"".join(b for n, b in sorted(uploads) if ".part-" in n)
    raw = subprocess.run(["zstd", "-dc"], input=blob,
                         capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
        m = tf.next()
        assert m.name == rel and m.size == size
        assert tf.extractfile(m).read() == data
    sha_name = gt.flat_name("P", rel) + ".sha256"
    sha_txt = dict(uploads)[sha_name].decode()
    for line in sha_txt.strip().splitlines():
        h, n = line.split()
        assert hashlib.sha256(dict(uploads)[n]).hexdigest() == h


def test_resume_after_crash(monkeypatch, tmp_path):
    data = bytes(12000)
    st, fs, uploads = _run_pipeline(data, "m.bin", monkeypatch, tmp_path,
                                    fail_after=2)
    assert fs["done"]
    blob = b"".join(b for n, b in sorted(uploads) if ".part-" in n)
    raw = subprocess.run(["zstd", "-dc"], input=blob,
                         capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
        m = tf.next()
        assert tf.extractfile(m).read() == data


def test_file_state_and_manifest(tmp_path, monkeypatch):
    st = gh.load_state()
    fs = gh.file_state(st, "P", "a.bin", 100)
    assert fs["frames"] == gt.n_frames(100) and not fs["done"]
    monkeypatch.setattr(gh, "STATE_DIR", tmp_path)
    gh.save_state(st)
    assert gh.load_state()["files"]["P/a.bin"]["size"] == 100


def test_hf_items(monkeypatch):
    import re
    monkeypatch.setattr(gh, "gh_request", lambda url, *a, **k: {
        "siblings": [
            {"rfilename": ".gitattributes", "size": 10},
            {"rfilename": "README.md", "size": 100},
            {"rfilename": "sub/model-00001.gguf", "size": 2 * 10**9},
        ]})
    items = gh.hf_items("o/r", "main", re.compile(r"\.gguf$"))
    assert [i["rel"] for i in items] == ["sub/model-00001.gguf"]
    assert items[0]["url"] == ("https://hf-mirror.com/o/r/resolve/main/"
                               "sub/model-00001.gguf")
    allit = gh.hf_items("o/r")
    assert {i["rel"] for i in allit} == {"README.md", "sub/model-00001.gguf"}
