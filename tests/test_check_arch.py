"""--has-mtp: synthetic GGUF headers -> exit 0 iff a NextN tensor is present."""
import struct
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "remote" / "check_arch.py"


def gguf(arch=b"qwen4exp", tensors=()):
    def s(b):
        return struct.pack("<Q", len(b)) + b
    buf = struct.pack("<IIQQ", 0x46554747, 3, len(tensors), 1)
    buf += s(b"general.architecture") + struct.pack("<I", 8) + s(arch)
    for t in tensors:
        buf += s(t.encode()) + struct.pack("<I", 0) + struct.pack("<I", 0) + struct.pack("<Q", 0)
    return buf


def run(tmp_path, tensors):
    f = tmp_path / "m.gguf"
    f.write_bytes(gguf(tensors=tensors))
    return subprocess.run([sys.executable, str(SCRIPT), "--has-mtp", str(f)],
                          capture_output=True, text=True)


def test_has_mtp_yes(tmp_path):
    r = run(tmp_path, ["token_embd.weight", "blk.40.nextn.hnorm.weight"])
    assert r.returncode == 0, r.stderr
    assert "mtp=yes" in r.stdout


def test_has_mtp_no(tmp_path):
    r = run(tmp_path, ["token_embd.weight", "blk.0.attn_q.weight"])
    assert r.returncode == 4, r.stderr
    assert "mtp=no" in r.stdout


def test_real_gguf_detection(tmp_path):
    # non-standard u32 block_count (this repo's quirk) must not break parsing
    def s(b):
        return struct.pack("<Q", len(b)) + b
    kv = s(b"qwen4exp.block_count") + struct.pack("<I", 4) + struct.pack("<I", 41)
    buf = struct.pack("<IIQQ", 0x46554747, 3, 1, 1) + kv
    buf += s(b"blk.40.nextn.hnorm.weight") + struct.pack("<I", 0) + struct.pack("<Q", 0)
    f = tmp_path / "m.gguf"
    f.write_bytes(buf)
    r = subprocess.run([sys.executable, str(SCRIPT), "--has-mtp", str(f)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "nextn_predict_layers=0" in r.stdout, r.stdout + r.stderr
