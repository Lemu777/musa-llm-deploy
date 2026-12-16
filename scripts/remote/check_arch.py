#!/usr/bin/env python3
"""GGUF architecture pre-flight checker — THE cost guardrail.

Local file (reads ~10 MB header only, no full-file hash):
  python3 check_arch.py <file.gguf>

Remote HF repo (L12: verify BEFORE renting any GPU — downloads only the
first FINGER_MB bytes over HTTP Range and fingerprints tensor names):
  python3 check_arch.py --finger <hf-repo-id> [filename]

Prints general.architecture + tensor-name fingerprint -> true layout
(qwen3moe / qwen3next / dense), then a verdict against the engine support
matrix. Exit 0 = supported / 3 = UNSUPPORTED (do NOT rent GPU yet).

GGUF v3 parsing notes (learned the hard way):
  - header: magic u32, version u32, tensor_count u64, kv_count u64  ("<IIQQ", 24 B)
  - kv types: 0 u8, 1 i8, 2 u16, 3 i16, 4 u32, 5 i32, 6 f32, 7 bool(1B),
              8 string, 9 array, 10 u64, 11 i64, 12 f64
  - array: elem_type u32, count u64, then payload
  - tensor offsets are RELATIVE to the aligned data section (not absolute)
"""
import io
import json
import os
import struct
import sys
import urllib.request

T_STR, T_ARR = 8, 9
SZ = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
FINGER_MB = int(os.environ.get("FINGER_MB", "16"))

# Engine -> architectures actually accepted (evidence-based).
# stock   = ollama-musa v0.11.7 (Moores prebuilt): old llama.cpp core.
# master  = llama.cpp master source (compile needed): qwen4exp/qwen3next
#           native support confirmed in llama-arch.cpp (LLM_ARCH_QWEN4EXP).
# NOTE on kv types: llama.cpp hparams kvs are written/read as u32 by design
# (template derives the type from the hparams field), so u32 block_count etc.
# are STANDARD, not a repacker quirk.
ENGINE_ARCHS = {
    "ollama-musa-0.11.7 (prebuilt)": {
        "qwen2", "qwen2moe", "qwen2vl", "qwen3", "qwen3moe",
        "llama", "llama4", "mistral", "mixtral", "gemma", "gemma2", "gemma3",
        "gemma3n", "phi2", "phi3", "qwen25vl",
        "deepseek2", "falcon", "starcoder2", "smoldocling",
    },
    "llama.cpp-master-musa (compile)": {
        "qwen4exp", "qwen3next", "qwen3moe", "qwen3", "qwen2moe",
    },
}
ENGINE_STOCK = "ollama-musa-0.11.7 (prebuilt)"
ENGINE_MASTER = "llama.cpp-master-musa (compile)"

# tensor-name fingerprints -> true layout family (the arch LABEL in metadata
# can be hand-written by repackers; tensor names are ground truth).
# ORDER MATTERS: hybrid SSM/indexer marks outrank plain-MoE marks — a
# qwen3next-family model also carries ffn_*_exps MoE tensors, so the MoE
# check alone misfires (real-world false positive: AtomicChat "qwen4exp").
Q3NEXT_MARKS = ("linear_attn", "gated_delta", "ssm_", "indexer.",
                "hyper_connection")                        # hybrid SSM / indexer
Q3MOE_MARKS = ("ffn_gate_exps", "ffn_up_exps", "ffn_down_exps",
               "mlp.experts.")                             # plain MoE


def classify(names):
    blob = "\n".join(names)
    if any(m in blob for m in Q3NEXT_MARKS):
        return "qwen3next-layout"
    if any(m in blob for m in Q3MOE_MARKS):
        return "qwen3moe-layout"
    if "ffn_gate." in blob or "ffn_down." in blob:
        return "dense-layout"
    return "?"


class Cursor:
    def __init__(self, data):
        self.f = io.BytesIO(data)
        self.short = False

    def need(self, n):
        pos = self.f.tell()
        ok = len(self.f.read(n)) == n
        self.f.seek(pos)
        if not ok:
            self.short = True
        return ok

    def u32(self):
        return struct.unpack("<I", self.f.read(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.f.read(8))[0]

    def rs(self):
        n = self.u64()
        return self.f.read(n)


def parse(data, want_tensors=False):
    """Returns (kvs, tensor_names, partial). partial=True if the buffer ended
    inside the tensor-info table (collected names still enough for fingerprint)."""
    c = Cursor(data)
    if not c.need(24):
        raise SystemExit("buffer too small for GGUF header")
    magic, ver, tc, kc = struct.unpack("<IIQQ", c.f.read(24))
    if magic != 0x46554747:
        raise SystemExit("not a GGUF file")

    kvs = {}
    for _ in range(kc):
        k = c.rs().decode("utf-8", "replace")
        t = c.u32()
        if t == T_STR:
            kvs[k] = c.rs()
        elif t == T_ARR:
            at, n = c.u32(), c.u64()
            if at in SZ:
                c.f.seek(n * SZ[at], 1)
            elif at == T_STR:
                for _ in range(n):
                    c.rs()
            else:
                raise ValueError(f"array elem type {at}")
        elif t in SZ:
            kvs[k] = c.f.read(SZ[t])
        else:
            raise ValueError(f"kv type {t}")
    names = []
    if want_tensors:
        for _ in range(tc):
            if not c.need(8):
                break
            names.append(c.rs().decode("utf-8", "replace"))
            nd = c.u32()
            if not c.need(8 * nd + 12):
                break
            c.f.seek(8 * nd + 4 + 8, 1)   # dims + type u32 + offset u64
    return kvs, names, (len(names) < tc)


def read_kvs(path):
    with open(path, "rb") as f:
        return parse(f.read(16 << 20), want_tensors=True)


def uval(v):
    """self-adaptive uint: standard GGUF writes u64, but non-standard
    repackers (e.g. this 'qwen4exp' repo) write u32 — trust the length."""
    if len(v) == 8: return struct.unpack("<Q", v)[0]
    if len(v) == 4: return struct.unpack("<I", v)[0]
    return 0


def hf_pick_file(repo, prefer="Q4_K_M"):
    url = f"https://hf-mirror.com/api/models/{repo}/tree/main"
    with urllib.request.urlopen(url, timeout=30) as r:
        tree = json.load(r)
    ggs = [e for e in tree if e["path"].endswith(".gguf")
           and not e["path"].startswith("mmproj")
           and e.get("size", 0) > (2 << 30)]   # drop mmproj/LoRA/adapter files
    single = [e for e in ggs if "of-000" not in e["path"]]
    first_shard = [e for e in ggs if "of-000" in e["path"]
                   and e["path"].rstrip(".gguf").endswith("00001")]
    pick = ([e for e in single if prefer in e["path"]]
            or [e for e in first_shard if prefer in e["path"]]
            or single or first_shard or ggs)
    return max(pick, key=lambda e: e.get("size", 0))["path"]


def finger(repo, filename=None):
    fn = filename or hf_pick_file(repo)
    url = f"https://hf-mirror.com/{repo}/resolve/main/{fn}"
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{(FINGER_MB << 20) - 1}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    print(f"repo      : {repo}")
    print(f"file      : {fn}  (fetched first {len(data) >> 20} MB via Range)")
    kvs, names, partial = parse(data, want_tensors=True)
    return kvs, names, partial


def verdict(arch, layout):
    stock = ENGINE_ARCHS[ENGINE_STOCK]
    master = ENGINE_ARCHS[ENGINE_MASTER]
    print(f"layout    : {layout}  (tensor-name fingerprint, ground truth)")
    if arch in stock:
        print(f"verdict   : OK — '{arch}' supported by the stock prebuilt {ENGINE_STOCK}.")
        return 0
    if arch in master:
        print(f"verdict   : ENGINE-LADDER — '{arch}' needs a master-core engine:")
        print("            MUSA: compile llama.cpp master with -DGGML_MUSA=1 in CARDLESS")
        print("            mode (CPU-only billing), then llama-server serves the GGUF")
        print("            directly — no manifest, no label patch needed.")
        print("            CUDA/macOS: stock ollama >= v0.40.x (prebuilt, one-shot).")
        return 3
    print(f"verdict   : UNSUPPORTED — '{arch}' unknown to all engines in the matrix;")
    print("            inspect tensor names + llama-arch.cpp before renting GPU.")
    return 3


def kv_bytes_per_tok(kvs, arch, kv_bits=16):
    """KV cache bytes per token = 2(K+V) * n_kv_heads * head_dim * n_layers
    * bytes/elem. q8_0 = 32 elems in 36 bytes -> 1.125 B/elem.
    Hybrid models (qwen3next linear-attn layers) over-count via block_count:
    conservative = smaller recommended ctx (safe direction). Returns None when
    the GGUF lacks the needed hparams."""
    def u(k):
        return uval(kvs.get(f"{arch}.{k}", b""))
    n_layers, n_kv, head_dim = u("block_count"), u("head_count_kv"), u("key_length")
    if not (n_layers and n_kv and head_dim):
        return None
    bpe = {16: 2.0, 8: 1.125}.get(kv_bits, 2.0)
    return 2 * n_kv * head_dim * n_layers * bpe


def recommend_ctx(free_gb, bpt):
    """floor-to-pow2 ctx that fits the KV budget (55% of free memory for KV,
    the rest covers weights + compute buffers)."""
    budget = free_gb * 0.55 * 2**30
    ctx = int(budget // bpt)
    p2 = 1 << (ctx.bit_length() - 1)
    return max(p2, 1024)


def main():
    # --has-mtp: exit 0 iff the GGUF embeds a NextN/MTP draft head (native
    # self-speculative decoding, no separate draft model needed).
    if len(sys.argv) > 2 and sys.argv[1] == "--has-mtp":
        kvs, names, partial = read_kvs(sys.argv[2])
        arch = kvs.get("general.architecture", b"?").decode()
        n = sum(".nextn." in t for t in names)
        layers = uval(kvs.get("nextn_predict_layers", b""))
        print(f"mtp={'yes' if n else 'no'}  nextn_tensors={n}  "
              f"nextn_predict_layers={layers}  arch={arch}")
        sys.exit(0 if n else 4)
    # --kv-budget <free_gb> [file]: max ctx the KV cache can afford (v4).
    if len(sys.argv) > 2 and sys.argv[1] == "--kv-budget":
        free_gb = float(sys.argv[2])
        if len(sys.argv) < 4:
            sys.exit("usage: check_arch.py --kv-budget <free_gb> <file.gguf | hf-repo>")
        if sys.argv[3].endswith(".gguf"):
            kvs, _, _ = read_kvs(sys.argv[3])
        else:
            kvs, _, _ = finger(sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
        arch = kvs.get("general.architecture", b"?").decode()
        b16 = kv_bytes_per_tok(kvs, arch, 16)
        b8 = kv_bytes_per_tok(kvs, arch, 8)
        print(f"arch={arch}  free={free_gb}G  kv_budget={round(free_gb*0.55, 1)}G")
        if not b16:
            print("verdict   : hparams missing (head_count_kv/key_length) - cannot budget")
            sys.exit(4)
        c16, c8 = recommend_ctx(free_gb, b16), recommend_ctx(free_gb, b8)
        print(f"kv f16    : {round(b16/1024, 1)} KB/tok -> max ctx {c16}")
        print(f"kv q8_0   : {round(b8/1024, 1)} KB/tok -> max ctx {c8}"
              + ("  (recommended)" if c8 > c16 else ""))
        print("note      : hybrid/full-attn-layer models over-count (conservative)")
        sys.exit(0)
    if len(sys.argv) > 2 and sys.argv[1] == "--finger":
        kvs, names, partial = finger(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        kvs, names, partial = read_kvs(sys.argv[1])
    arch = kvs.get("general.architecture", b"?").decode()
    name = kvs.get("general.name", b"?").decode("utf-8", "replace")
    n_layers = uval(kvs.get(f"{arch}.block_count", b""))
    n_expert = uval(kvs.get(f"{arch}.expert_count", b""))
    ctx = uval(kvs.get(f"{arch}.context_length", b""))
    print(f"name      : {name}")
    print(f"arch label: {arch}")
    print(f"layers    : {n_layers}   experts: {n_expert}   ctx: {ctx}")
    if names:
        print(f"tensors   : {len(names)} parsed" + (" (partial)" if partial else ""))
        print(f"sample    : {names[0]} | {names[-1]}")
    sys.exit(verdict(arch, classify(names) if names else "?"))


if __name__ == "__main__":
    main()
