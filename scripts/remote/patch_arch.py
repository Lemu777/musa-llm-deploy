#!/usr/bin/env python3
"""In-place GGUF architecture patch: qwen4exp -> qwen3next.

Rebuilds the whole metadata region (header + kvs + tensor infos + padding)
with two byte-neutral edits (+1 arch, -1 general.name), asserts the rebuilt
region ends exactly at the original tensor-data start, then writes in place.
No 38GB copy; metadata section is only ~1-2 MB.
"""
import struct, sys

GGUF_MAGIC = 0x46554747  # 'GGUF'
T_STR = 8
T_ARR = 9
SZ = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class R:
    def __init__(self, f):
        self.f = f

    def u32(self):
        return struct.unpack("<I", self.f.read(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.f.read(8))[0]

    def s(self):
        n = self.u64()
        return self.f.read(n)

    def raw_value(self, t):
        if t in SZ:
            return self.f.read(SZ[t])
        if t == T_STR:
            return struct.pack("<Q", 0) + b""  # placeholder, replaced below
        if t == T_ARR:
            at, n = self.u32(), self.u64()
            return struct.pack("<IQ", at, n) + self.f.read(0) + self._arr_payload(at, n)
        raise ValueError(t)

    def _arr_payload(self, at, n):
        if at in SZ:
            return self.f.read(n * SZ[at])
        if at == T_STR:
            out = bytearray()
            for _ in range(n):
                ln = self.u64()
                out += struct.pack("<Q", ln) + self.f.read(ln)
            return bytes(out)
        raise ValueError(f"array of {at}")


def enc_str(b):
    return struct.pack("<Q", len(b)) + b


def main(path):
    f = open(path, "r+b")
    magic, ver, tcount, kvcount = struct.unpack("<IIQQ", f.read(24))
    assert magic == GGUF_MAGIC, "not GGUF"
    r = R(f)
    kvs = []  # (key, type, raw_encoded_value)
    arch_i = name_i = None
    for i in range(kvcount):
        key = r.s()
        t = r.u32()
        if t == T_STR:
            ln = r.u64()
            raw = struct.pack("<Q", ln) + f.read(ln)
        elif t == T_ARR:
            at, n = r.u32(), r.u64()
            raw = struct.pack("<IQ", at, n) + r._arr_payload(at, n)
        else:
            raw = f.read(SZ[t])
        kvs.append((key, t, raw))
        if key == b"general.architecture":
            arch_i = i
        if key == b"general.name":
            name_i = i
    assert arch_i is not None, "no arch kv"
    cur = kvs[arch_i][2][8:]
    if cur != b"qwen4exp":
        print(f"arch={cur!r} not qwen4exp — abort (no change)")
        sys.exit(1)
    assert name_i is not None, "no general.name kv"
    nraw = kvs[name_i][2]
    (nlen,) = struct.unpack("<Q", nraw[:8])
    assert nlen > 8, "name too short to shave"
    # edits: arch +1 byte, name -1 byte => net 0
    kvs[arch_i] = (kvs[arch_i][0], kvs[arch_i][1], enc_str(b"qwen3next"))
    kvs[name_i] = (kvs[name_i][0], kvs[name_i][1], enc_str(nraw[8:-1]))
    # tensor infos follow
    tinfos = bytearray()
    first_off = None
    for _ in range(tcount):
        name = r.s()
        nd = r.u32()
        dims = f.read(8 * nd)
        ttype = r.u32()
        off = r.u64()
        if first_off is None:
            first_off = off
        tinfos += enc_str(name) + struct.pack("<I", nd) + dims + struct.pack("<I", ttype) + struct.pack("<Q", off)
    end_meta = f.tell()
    # GGUF V3: tensor offsets are RELATIVE to the data section, which starts at
    # the alignment-aligned position after metadata (general.alignment, default 32)
    align = 32
    for key, t, raw in kvs:
        if key == b"general.alignment" and t == 4:
            align = struct.unpack("<I", raw)[0]
    data_start = (end_meta + align - 1) // align * align
    assert end_meta <= data_start, "metadata parse overrun"
    # rebuild
    out = bytearray()
    out += struct.pack("<IIQQ", magic, ver, tcount, kvcount)
    for key, t, raw in kvs:
        out += enc_str(key) + struct.pack("<I", t) + raw
    out += tinfos
    out += b"\x00" * (data_start - len(out))
    assert len(out) == data_start, f"rebuild size {len(out)} != data_start {data_start}"
    # backup original metadata region
    f.seek(0)
    with open(path + ".metabak", "wb") as b:
        b.write(f.read(data_start))
    f.seek(0)
    f.write(bytes(out))
    f.close()
    print(f"patched: qwen4exp->qwen3next, metadata {end_meta}B == data_start {data_start}B ✓ in-place, backup at .metabak")


if __name__ == "__main__":
    main(sys.argv[1])
