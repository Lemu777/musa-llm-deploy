"""v4 device-profile pure-function tests: pick_profile / decide_asr /
build_ladder / build_config / serve_lines / check_arch KV budget math."""
import importlib.util
import json
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(
        name, str(ROOT / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


probe = _load("probe_device", "scripts/remote/probe_device.py")
ca = _load("check_arch", "scripts/remote/check_arch.py")
PROFILES = probe.load_profiles()
BY_ID = {p["id"]: p for p in PROFILES}


def facts(**kw):
    f = {"platform": "cpu", "cpu_cores": 8, "cpu_physical": 8,
         "cpu_perf_cores": None, "cpu_hyperthread": False, "cpu_numa": 1,
         "cpu_model": "AMD EPYC", "ram_gb": 32, "swap_gb": 0, "disk": "ssd",
         "gpu": None}
    f.update(kw)
    return f


# ---- pick_profile: every curated platform lands on its profile -------------

def _gpu(name, vram, backend="cuda", arch=""):
    return {"name": name, "vram_gb": vram, "backend": backend, "arch": arch}


def test_strix_halo_128():
    p = probe.pick_profile(facts(platform="amd", ram_gb=128,
                                gpu=_gpu("AMD Radeon AI MAX+ 395", 128,
                                         "vulkan", "gfx1151")), PROFILES)
    assert p["id"] == "strix-halo-128"


def test_strix_halo_64():
    p = probe.pick_profile(facts(platform="amd", ram_gb=64,
                                 gpu=_gpu("Radeon 8060S", 64, "vulkan",
                                          "gfx1151")), PROFILES)
    assert p["id"] == "strix-halo-64"


def test_strix_point_890m():
    p = probe.pick_profile(facts(platform="amd", ram_gb=32,
                                 gpu=_gpu("AMD Radeon 890M", 32, "vulkan",
                                          "gfx1150")), PROFILES)
    assert p["id"] == "strix-point"


def test_nvidia_tesla_ladder():
    cases = {"V100-SXM2-32GB": ("nvidia-v100", 32),
             "Tesla P40": ("nvidia-p40", 24),
             "Tesla T4": ("nvidia-t4", 15),
             "NVIDIA A100-SXM4-80GB": ("nvidia-a100", 80),
             "NVIDIA A10": ("nvidia-a10", 23),
             "NVIDIA L40S": ("nvidia-ada", 48),
             "NVIDIA GeForce RTX 4090": ("nvidia-generic", 24)}
    for name, (pid, vram) in cases.items():
        p = probe.pick_profile(facts(platform="nvidia", ram_gb=64,
                                     gpu=_gpu(name, vram)), PROFILES)
        assert p["id"] == pid, name


def test_apple_and_musa_and_cpu():
    assert probe.pick_profile(facts(
        platform="apple", ram_gb=16,
        gpu=_gpu("Apple M1", 16, "metal")), PROFILES)["id"] == "apple-m1"
    assert probe.pick_profile(facts(
        platform="apple", ram_gb=64,
        gpu=_gpu("Apple M4 Max", 64, "metal")), PROFILES)["id"] == "apple-m-series"
    assert probe.pick_profile(facts(
        platform="musa", ram_gb=64,
        gpu=_gpu("Moore Threads MUSA GPU", 0, "musa")), PROFILES)["id"] == "musa-s4000"
    assert probe.pick_profile(facts(platform="cpu"), PROFILES)["id"] == "cpu-generic"


def test_strix_halo_ram_boundary():
    # 96G is the 128G profile floor; 95G falls to the 64G profile
    assert probe.pick_profile(facts(
        platform="amd", ram_gb=96,
        gpu=_gpu("AI Max+ 395", 96, "vulkan", "gfx1151"),
    ), PROFILES)["id"] == "strix-halo-128"
    assert probe.pick_profile(facts(
        platform="amd", ram_gb=90,
        gpu=_gpu("AI Max+ 395", 90, "vulkan", "gfx1151"),
    ), PROFILES)["id"] == "strix-halo-64"


# ---- decide_asr: asr-pro matrix, GPU lane requires backend=cuda ------------

def test_asr_cuda_matrix():
    d = probe.decide_asr(facts(gpu=_gpu("A100", 80)))
    assert (d["model"], d["compute_type"], d["beam_size"]) == \
        ("large-v3", "float16", 5)
    d = probe.decide_asr(facts(gpu=_gpu("A10", 12)))
    assert (d["model"], d["compute_type"]) == ("large-v3", "int8_float16")
    d = probe.decide_asr(facts(gpu=_gpu("T4", 6)))
    assert d["model"] == "medium"
    d = probe.decide_asr(facts(gpu=_gpu("small", 3)))
    assert d["model"] == "small"
    assert d["vad_filter"] is True


def test_asr_unified_memory_falls_back_to_cpu():
    # ctranslate2 has no Metal/HIP/Vulkan lane -> unified-memory GPU = cpu lane
    d = probe.decide_asr(facts(ram_gb=64, cpu_cores=10,
                               gpu=_gpu("Apple M4 Max", 64, "metal")))
    assert d["device"] == "cpu" and d["model"] == "medium"


def test_asr_cpu_matrix():
    assert probe.decide_asr(facts(ram_gb=32, cpu_cores=16))["model"] == "medium"
    assert probe.decide_asr(facts(ram_gb=8, cpu_cores=4))["model"] == "small"
    assert probe.decide_asr(facts(ram_gb=4, cpu_cores=2))["model"] == "base"


# ---- build_ladder: profile fa/KV/MTP + safe fallback rung ------------------

def test_ladder_aggressive_profile_appends_safe_rung():
    l = probe.build_ladder(BY_ID["strix-halo-128"]).split()
    assert l[0] == "262144:1:q8_0:q8_0:1"
    assert l[-1] == "16384:0:f16:f16:0"
    assert len(l) == len(BY_ID["strix-halo-128"]["ctx_ladder"]) + 1


def test_ladder_conservative_profile_no_extra_rung():
    # V100 (fa off, KV f16, mtp) - all rungs identical to the safe rung tail
    l = probe.build_ladder(BY_ID["nvidia-v100"]).split()
    assert l[0] == "131072:0:f16:f16:1"
    assert l[-1] == "16384:0:f16:f16:0"


# ---- build_config / serve_lines --------------------------------------------

def test_build_config_threads_and_batch():
    f = facts(platform="amd", ram_gb=128, cpu_cores=32, cpu_physical=16,
              gpu=_gpu("AI Max+ 395", 128, "vulkan", "gfx1151"))
    cfg = probe.build_config(f, BY_ID["strix-halo-128"])
    assert cfg["parallel"] == 1
    assert cfg["batch_args"] == "-b 2048 -ub 1024"
    assert "--threads 16" in cfg["thread_args"]
    assert "--threads-batch 32" in cfg["thread_args"]
    assert cfg["env"]["GGML_VK_MMID_ROWLISTS"] == "1"
    assert cfg["jobs"]["cpu_jobs"] == 15 and cfg["jobs"]["io_jobs"] == 96


def test_serve_lines_eval_safe():
    import shlex
    cfg = probe.build_config(facts(platform="amd", ram_gb=128,
                                   gpu=_gpu("AI Max+ 395", 128, "vulkan",
                                            "gfx1151")), BY_ID["strix-halo-128"])
    out = probe.serve_lines(cfg)
    ns = {}
    for line in out.splitlines():          # bash-sourceable: parse with shlex
        line = line.replace("export ", "")
        k, v = line.split("=", 1)
        ns[k] = shlex.split(v)[0]
    assert ns["DEV_PROFILE"] == "strix-halo-128"
    assert ns["DEV_LADDER"].startswith("262144:1:q8_0:q8_0:1")
    assert ns["GGML_VK_FA_WAVE32"] == "0"


# ---- check_arch KV budget math ---------------------------------------------

def test_kv_bytes_per_tok_qwen3_32b():
    def u64(n):
        return struct.pack("<Q", n)
    kvs = {"qwen3.block_count": u64(64), "qwen3.head_count_kv": u64(8),
           "qwen3.key_length": u64(128)}
    assert ca.kv_bytes_per_tok(kvs, "qwen3", 16) == 262144.0
    assert ca.kv_bytes_per_tok(kvs, "qwen3", 8) == 147456.0
    assert ca.kv_bytes_per_tok({"qwen3.block_count": u64(64)}, "qwen3") is None


def test_recommend_ctx_pow2_floor():
    # 80G free, q8_0 147456 B/tok -> budget 44G -> ~320k -> floor 262144
    assert ca.recommend_ctx(80, 147456.0) == 262144
    # 24G free, f16 262144 B/tok -> ~54k -> floor 32768
    assert ca.recommend_ctx(24, 262144.0) == 32768


def test_devices_json_shape():
    assert len(PROFILES) >= 15
    ids = [p["id"] for p in PROFILES]
    assert len(ids) == len(set(ids))
    for p in PROFILES:
        assert p["match"]["platform"] in {"musa", "nvidia", "amd", "apple", "cpu"}
        assert p["ctx_ladder"] == sorted(p["ctx_ladder"], reverse=True)
        assert p["fa"] in ("on", "off")
        assert p["kv_k"] in ("f16", "q8_0") and p["kv_v"] in ("f16", "q8_0")
    # catch-all profiles must be last within their platform group
    assert ids.index("nvidia-generic") > ids.index("nvidia-v100")
    assert ids.index("cpu-generic") == len(ids) - 1
