#!/usr/bin/env python3
"""Zero-copy GGUF import into the ollama blob store (rename + manifest).

No 36GB copy: the GGUF is renamed into models/blobs/ and a manifest is
written so ollama exposes it as "qwen4u". Idempotent — existing manifest
means done. If the GGUF path is gone but a >30GB blob exists, reuses it
(recover after a partial re-run or a platform rsync wipe).

Hard-won manifest facts (all verified on a live MUSA box):
  - manifest dir MUST be  manifests/registry.ollama.ai/library/<name>/<tag>
    (short-name API requests resolve against registry.ollama.ai, NOT
    registry.localhost — wrong dir = tags lists fine but generate 404s)
  - config blob: rootfs.diff_ids MUST be ["sha256:<gguf_sha>"] (a LIST);
    an empty string is rejected silently and the model never appears
  - manifest config.size must equal the actual config blob byte length
"""
import hashlib, json, os, sys, time

GGUF = os.environ.get("GGUF_PATH",
    "/root/autodl-tmp/qwen-deploy/models/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf")
MODELS_DIR = os.environ.get("OLLAMA_MODELS", "/root/autodl-tmp/qwen-deploy/models")
NAME = "qwen4u"
ARCH_HINT = os.environ.get("MODEL_ARCH", "qwen3")   # config.model_family — must be
                                                    # an arch the engine KNOWS
blobs = os.path.join(MODELS_DIR, "blobs")
mani_dir = os.path.join(MODELS_DIR, "manifests", "registry.ollama.ai", "library", NAME)
mani_path = os.path.join(mani_dir, "latest")
os.makedirs(blobs, exist_ok=True)
os.makedirs(mani_dir, exist_ok=True)

if os.path.exists(mani_path):
    print("[import] manifest exists, skip"); sys.exit(0)

def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    return h.hexdigest()

src = None; digest = None
if os.path.exists(GGUF):
    src = GGUF
    print("[import] hashing gguf ..."); t0 = time.time()
    digest = sha256_file(src)
    print(f"[import] sha256 done in {time.time()-t0:.0f}s")
else:
    for n in os.listdir(blobs):
        if n.startswith("sha256-"):
            p = os.path.join(blobs, n)
            if os.path.getsize(p) > 30 << 30:
                src = p; digest = n[7:]
                print("[import] reusing existing blob"); break
if not src:
    print("[import] FATAL no model payload"); sys.exit(1)

model_digest = "sha256:" + digest
model_blob = os.path.join(blobs, "sha256-" + digest)

cfg = {"model_format": "gguf", "model_family": ARCH_HINT, "model_type": "35B",
       "file_type": "Q4_K_M", "os": "linux", "architecture_runtime": "amd64",
       "rootfs": {"type": "layers", "diff_ids": ["sha256:" + digest]}}
cfg_b = json.dumps(cfg, separators=(",", ":")).encode()
cfg_hex = hashlib.sha256(cfg_b).hexdigest()
with open(os.path.join(blobs, "sha256-" + cfg_hex), "wb") as f:
    f.write(cfg_b)

if src != model_blob:
    os.rename(src, model_blob)   # atomic completion marker

manifest = {
    "schemaVersion": 2,
    "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
    "config": {"mediaType": "application/vnd.docker.container.image.v1+json",
               "digest": "sha256:" + cfg_hex, "size": len(cfg_b)},
    "layers": [{"mediaType": "application/vnd.ollama.image.model",
                "digest": model_digest, "size": os.path.getsize(model_blob)}],
}
tmp = mani_path + ".tmp"
with open(tmp, "w") as f:
    json.dump(manifest, f, separators=(",", ":"))
os.rename(tmp, mani_path)
print("[import] qwen4u ready (zero-copy)")
