#!/usr/bin/env python3
"""gh_tar.py — deterministic tar-stream + volume math for GitHub hosting.

The hosted asset layout is (one zstd frame per volume, frame k covers
tar-stream bytes [k*BLOCK, (k+1)*BLOCK)):

    <Pack>__<rel with '/' -> '__'>.tar.zst.part-NN     (asset per volume)
    <Pack>__<rel with '/' -> '__'>.tar.zst.sha256      (sha256sum of volumes)

`cat part-* | zstd -dc | tar -xf` restores the file (pack_assets.sh join).
Frame-per-volume keeps every asset < 2GiB and makes resume deterministic:
uploaded parts are always a prefix of frames, so restart offset = n*BLOCK.
"""

import time

BLOCK = 1536 * (1 << 20)          # tar-stream bytes per frame/volume (<2GiB cap)
TAR_HDR = 512
TAR_EOF = 1024                     # two zero blocks end-of-archive marker


def flat_name(pack, rel):
    """pack='GLM-OCR', rel='a/b.gguf' -> 'GLM-OCR__a__b.gguf.tar.zst'."""
    return f"{pack}__{rel.replace('/', '__')}.tar.zst"


def unflat_name(pack, asset):
    """Inverse of flat_name; returns rel or None if not this pack's asset."""
    p = f"{pack}__"
    if not asset.startswith(p) or not asset.endswith(".tar.zst"):
        return None
    return asset[len(p):-len(".tar.zst")].replace("__", "/")


def part_names(base, count):
    return [f"{base}.part-{i:02d}" for i in range(count)]


def stream_len(size):
    """Total tar-stream bytes: header + data + pad + EOF."""
    return TAR_HDR + size + (-size % 512) + TAR_EOF


def n_frames(size):
    return max(1, (stream_len(size) + BLOCK - 1) // BLOCK)


def file_pos_at(offset):
    """tar-stream offset -> source-file read position (Range start)."""
    return max(0, offset - TAR_HDR)


def pad_for(size):
    return b"\0" * (-size % 512)


def _octal(n, width):
    s = f"{n:0{width - 1}o}\0"
    return s.encode()


def tar_header(name, size, mode=0o644, mtime=None):
    """512-byte ustar header (GNU tar compatible)."""
    name_b = name.encode()
    prefix_b = b""
    if len(name_b) > 100:
        cut = name_b[:155].rfind(b"/")
        if cut <= 0:
            raise ValueError(f"tar name too long: {name}")
        prefix_b, name_b = name_b[:cut], name_b[cut + 1:]
    mtime = int(mtime if mtime is not None else 0)   # deterministic: same bytes every run
    buf = bytearray(512)
    buf[0:len(name_b)] = name_b            # name[100]
    buf[100:108] = _octal(mode, 8)         # mode
    buf[108:116] = _octal(0, 8)            # uid
    buf[116:124] = _octal(0, 8)            # gid
    buf[124:136] = _octal(size, 12)        # size
    buf[136:148] = _octal(mtime, 12)       # mtime
    buf[156] = ord("0")                    # typeflag: regular file
    buf[257:263] = b"ustar\0"              # magic
    buf[263:265] = b"00"                   # version
    buf[265:273] = b"root".ljust(8, b"\0")    # uname (exact 8: bytearray
    buf[297:305] = b"root".ljust(8, b"\0")    # gname  shrinks on mismatch!)
    buf[345:345 + len(prefix_b)] = prefix_b  # prefix[155]
    buf[148:156] = b" " * 8                # checksum field = spaces
    chk = sum(buf)
    buf[148:156] = f"{chk:06o}\0 ".encode()
    return bytes(buf)


def emit_tail(chunks, size, offset):
    """Yield tar-stream bytes from stream `offset` (>= TAR_HDR, block-aligned
    resume) through end: remaining data + pad + EOF. `chunks` yields source
    file bytes; the caller emits tar_header() first when offset == 0."""
    assert offset >= TAR_HDR or offset == 0
    data_pos = max(0, offset - TAR_HDR)
    if data_pos > size:
        data_pos = size                 # only pad/EOF remain
    for c in chunks:
        if data_pos >= size:
            break
        need = size - data_pos
        if len(c) > need:
            yield c[:need]
            data_pos = size
        else:
            yield c
            data_pos += len(c)
    if data_pos < size:
        raise ValueError(f"chunks short by {size - data_pos} bytes")
    tail = (-size % 512) + TAR_EOF
    if tail:
        yield b"\0" * tail
