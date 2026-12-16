#!/usr/bin/env python3
"""gpu-llm-deploy device probe — hardware facts -> optimal llama.cpp config.

Separation of concerns (asr-pro pattern): gather_facts() talks to the machine;
pick_profile(facts) / decide_asr(facts) / build_config(facts, profile) are PURE
functions (unit-tested in tests/test_probe_device.py) mapping facts -> config.

Profiles live in scripts/manifests/devices.json (single source of truth, ~16
curated device profiles: Strix Halo/Point, NVIDIA Tesla ladder, Apple M-series,
MUSA, CPU fallback). Also absorbs hw-maximizer: physical/logical cores, HT,
NUMA, swap, disk type, and parallelism hints (cpu/io/mem jobs).

Usage:
  probe_device.py              # human summary
  probe_device.py --json       # {"facts":..., "profile":..., "config":...}
  probe_device.py --serve      # bash-sourceable DEV_* lines for serve.sh
  probe_device.py --asr        # one-line ASR config (asr-pro matrix)
"""

import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEVICES = HERE.parent / "manifests" / "devices.json"
CACHE = Path.home() / ".cache" / "gpu-llm-deploy"


def load_profiles():
    return json.loads(DEVICES.read_text())["profiles"]


# ---------------------------------------------------------------------------
# fact gathering (side effects: subprocesses, /proc & /sys reads)
# ---------------------------------------------------------------------------

def _sh(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout).stdout
    except Exception:
        return ""


def _cpu_topology():
    logical = os.cpu_count() or 1
    physical, model, perf = None, "unknown", None
    if platform.system() == "Darwin":
        physical = int(_sh(["sysctl", "-n", "hw.physicalcpu"]).strip() or 0) or logical
        perf = int(_sh(["sysctl", "-n", "hw.perflevel0.physicalcpu"]).strip() or 0) or physical
        model = _sh(["sysctl", "-n", "machdep.cpu.brand_string"]).strip() or model
    else:
        txt = Path("/proc/cpuinfo").read_text() if Path("/proc/cpuinfo").exists() else ""
        pairs = set()
        for block in txt.split("\n\n"):
            pid = re.search(r"physical id\s*:\s*(\d+)", block)
            cid = re.search(r"core id\s*:\s*(\d+)", block)
            if pid and cid:
                pairs.add((pid.group(1), cid.group(1)))
        if pairs:
            physical = len(pairs)
        m = re.search(r"model name\s*:\s*(.+)", txt)
        if m:
            model = m.group(1).strip()
    physical = physical or logical
    numa = 1
    node = Path("/sys/devices/system/node/online")
    if node.exists():
        n = node.read_text().strip()
        if "-" in n:
            numa = int(n.split("-")[1]) - int(n.split("-")[0]) + 1
    return {"cpu_cores": logical, "cpu_physical": physical,
            "cpu_perf_cores": perf, "cpu_hyperthread": logical > physical,
            "cpu_numa": numa, "cpu_model": model}


def _ram_swap_disk():
    ram = swap = 0
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        txt = meminfo.read_text()
        ram = int(re.search(r"MemTotal:\s+(\d+)", txt).group(1)) // 2**20
        m = re.search(r"SwapTotal:\s+(\d+)", txt)
        swap = (int(m.group(1)) // 2**20) if m else 0
    elif platform.system() == "Darwin":
        ram = int(_sh(["sysctl", "-n", "hw.memsize"]).strip() or 0) // 2**30
    disk = "ssd" if platform.system() == "Darwin" else "unknown"
    blk = Path("/sys/block")
    if blk.exists():
        for d in sorted(blk.glob("*/queue/rotational")):
            dev = d.parts[-3]
            if re.match(r"(loop|ram|zram|dm-|sr)", dev):
                continue
            rot = d.read_text().strip()
            if rot in ("0", "1"):
                disk = "ssd" if rot == "0" else "hdd"
                break
    return {"ram_gb": ram, "swap_gb": swap, "disk": disk}


def _gpu(facts):
    """-> {"name", "vram_gb", "backend", "arch"} or None. arch = amd gfx id."""
    if shutil.which("mx-smi") or shutil.which("mthreads-gmi") or \
       "Moore Threads" in _sh(["lspci"]):
        return {"name": "Moore Threads MUSA GPU", "vram_gb": 0,
                "backend": "musa", "arch": ""}
    if shutil.which("nvidia-smi"):
        out = _sh(["nvidia-smi", "--query-gpu=name,memory.total",
                   "--format=csv,noheader,nounits"])
        if out.strip():
            name, mb = out.strip().splitlines()[0].split(", ")
            return {"name": name.strip(), "vram_gb": round(int(mb) / 1024, 1),
                    "backend": "cuda", "arch": ""}
    if platform.system() == "Darwin":
        name = facts.get("cpu_model", "")
        if re.search(r"Apple", name):
            # unified memory: GPU shares RAM (Metal cap ~75%, sysctl raises)
            return {"name": name, "vram_gb": facts.get("ram_gb", 0),
                    "backend": "metal", "arch": ""}
        return None
    # AMD: rocminfo gfx id, else lspci product name
    gfx = ""
    roc = _sh(["rocminfo"])
    m = re.search(r"gfx\d+[0-9a-zA-Z]*", roc)
    if m:
        gfx = m.group(0)
    lspci = _sh(["lspci"])
    amdlines = [l for l in lspci.splitlines()
                if re.search(r"VGA|Display|3D", l) and
                re.search(r"AMD/ATI|Radeon|Advanced Micro", l, re.I)]
    name = amdlines[0].split(":", 2)[-1].strip() if amdlines else ""
    if not gfx and name:
        if "8060S" in name:
            gfx = "gfx1151"
        elif "890M" in name:
            gfx = "gfx1150"
    if name or gfx:
        return {"name": name or f"AMD GPU ({gfx})", "vram_gb": 0,
                "backend": "vulkan", "arch": gfx}
    return None


def _platform(facts, gpu):
    if shutil.which("mx-smi") or shutil.which("mthreads-gmi") or \
       "Moore Threads" in _sh(["lspci"]):
        return "musa"
    if shutil.which("nvidia-smi"):
        return "nvidia"
    if platform.system() == "Darwin":
        return "apple"
    if gpu and gpu.get("backend") == "vulkan":
        return "amd"
    return "cpu"


def gather_facts():
    facts = {"os": f"{platform.system()}/{platform.machine()}",
             "python": platform.python_version()}
    facts.update(_cpu_topology())
    facts.update(_ram_swap_disk())
    gpu = _gpu(facts)
    facts["gpu"] = gpu  # None when absent (asr-pro compatible)
    facts["platform"] = _platform(facts, gpu)
    facts["engine_found"] = bool(shutil.which("llama-server")) or \
        bool(shutil.which("ollama"))
    return facts


# ---------------------------------------------------------------------------
# pure decision layer (unit-tested)
# ---------------------------------------------------------------------------

def pick_profile(facts, profiles):
    """First profile whose match{} hits. hay = gpu name + cpu model + gfx."""
    gpu = facts.get("gpu") or {}
    hay = " ".join(filter(None, [gpu.get("name") or "",
                                 facts.get("cpu_model") or "",
                                 gpu.get("arch") or ""]))
    ram = facts.get("ram_gb") or 0
    vram = gpu.get("vram_gb") or 0
    for p in profiles:
        m = p.get("match", {})
        if m.get("platform") and m["platform"] != facts.get("platform"):
            continue
        if m.get("vendor_regex") and not re.search(m["vendor_regex"], hay):
            continue
        if m.get("min_ram_gb") and ram < m["min_ram_gb"]:
            continue
        if m.get("max_ram_gb") and ram > m["max_ram_gb"]:
            continue
        if m.get("min_vram_gb") and vram < m["min_vram_gb"]:
            continue
        if m.get("max_vram_gb") and vram > m["max_vram_gb"]:
            continue
        return p
    return None


def decide_asr(f):
    """asr-pro decision matrix. GPU path requires backend=cuda (ctranslate2
    supports CUDA only - Metal/HIP/Vulkan/MUSA fall back to CPU lanes)."""
    gpu, cores, ram = f.get("gpu"), f.get("cpu_cores", 1), f.get("ram_gb", 0)
    if gpu and gpu.get("backend") == "cuda":
        v = gpu.get("vram_gb") or 0
        if v >= 20:
            model, ct, beam = "large-v3", "float16", 5
        elif v >= 10:
            model, ct, beam = "large-v3", "int8_float16", 5
        elif v >= 5:
            model, ct, beam = "medium", "int8_float16", 5
        else:
            model, ct, beam = "small", "int8_float16", 1
        cfg = {"device": "cuda", "model": model, "compute_type": ct,
               "beam_size": beam, "cpu_threads": 4}
    else:
        if ram >= 16 and cores >= 8:
            model, ct, beam = "medium", "int8", 5
        elif ram >= 8:
            model, ct, beam = "small", "int8", 1
        else:
            model, ct, beam = "base", "int8", 1
        cfg = {"device": "cpu", "model": model, "compute_type": ct,
               "beam_size": beam, "cpu_threads": max(4, cores)}
    cfg.update({"num_workers": 1, "vad_filter": True,
                "word_timestamps": False, "language": None})
    return cfg


def build_ladder(p):
    """profile -> serve.sh ladder 'ctx:fa:ctk:ctv:spec ...' + one safe rung."""
    fa = 1 if p.get("fa") == "on" else 0
    k, v = p.get("kv_k", "f16"), p.get("kv_v", "f16")
    mtp = 1 if p.get("mtp") else 0
    rungs = [f"{ctx}:{fa}:{k}:{v}:{mtp}" for ctx in p.get("ctx_ladder", [32768])]
    safe = f"{p.get('ctx_ladder', [32768])[-1]}:0:f16:f16:0"
    if rungs[-1] != safe:
        rungs.append(safe)
    return " ".join(rungs)


def resolve_threads(hint, facts):
    if hint == "physical":
        return facts.get("cpu_physical") or facts.get("cpu_cores")
    if hint == "perf_cores":
        return facts.get("cpu_perf_cores") or facts.get("cpu_physical") \
            or facts.get("cpu_cores")
    if hint == "logical":
        return facts.get("cpu_cores")
    return None


def build_config(facts, p):
    """facts+profile -> serve config (superset of v3.1 tuned.* fields)."""
    b = p.get("batch") or {}
    bargs = []
    if b.get("b"):
        bargs += ["-b", str(b["b"])]
    if b.get("ub"):
        bargs += ["-ub", str(b["ub"])]
    targs = []
    t = resolve_threads(p.get("threads_hint"), facts)
    tb = resolve_threads(p.get("threads_batch_hint"), facts)
    if t:
        targs += ["--threads", str(t)]
    if tb:
        targs += ["--threads-batch", str(tb)]
    logical = facts.get("cpu_cores") or 1
    physical = facts.get("cpu_physical") or logical
    return {
        "profile": p["id"], "label": p.get("label"),
        "engine_hint": p.get("engine_hint"),
        "fa": p.get("fa"), "kv_k": p.get("kv_k"), "kv_v": p.get("kv_v"),
        "parallel": p.get("parallel", 1),
        "batch_args": " ".join(bargs), "thread_args": " ".join(targs),
        "extra_flags": p.get("extra_flags", []),
        "env": p.get("env_preload", {}),
        "mtp": bool(p.get("mtp")),
        "ladder": build_ladder(p),
        "vram_policy": p.get("vram_policy"),
        # hw-maximizer parallelism hints
        "jobs": {"cpu_jobs": max(1, physical - 1),
                 "io_jobs": min(logical * 3, 128),
                 "mem_jobs": max(2, physical // 2)},
        "asr": decide_asr(facts),
        "notes": p.get("notes"),
        "src": p.get("src"),
    }


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------

def serve_lines(cfg):
    out = [
        f"DEV_PROFILE={shlex.quote(cfg['profile'])}",
        f"DEV_FA={shlex.quote(str(cfg['fa']))}",
        f"DEV_CTK={shlex.quote(str(cfg['kv_k']))}",
        f"DEV_CTV={shlex.quote(str(cfg['kv_v']))}",
        f"DEV_PARALLEL={shlex.quote(str(cfg['parallel']))}",
        f"DEV_MTP={1 if cfg['mtp'] else 0}",
        f"DEV_LADDER={shlex.quote(cfg['ladder'])}",
        f"DEV_BARGS={shlex.quote(cfg['batch_args'])}",
        f"DEV_TARGS={shlex.quote(cfg['thread_args'])}",
        f"DEV_EXTRA={shlex.quote(' '.join(map(str, cfg['extra_flags'])))}",
    ]
    out += [f"export {k}={shlex.quote(str(v))}" for k, v in cfg["env"].items()]
    return "\n".join(out) + "\n"


def main():
    args = sys.argv[1:]
    profiles = load_profiles()
    facts = gather_facts()
    p = pick_profile(facts, profiles)
    cfg = build_config(facts, p) if p else None
    if cfg:
        CACHE.mkdir(parents=True, exist_ok=True)
        (CACHE / "device.json").write_text(
            json.dumps({"facts": facts, "profile": p, "config": cfg},
                       ensure_ascii=False, indent=1))
    if "--serve" in args:
        sys.stdout.write(serve_lines(cfg) if cfg else "")
        return 0
    if "--asr" in args:
        print(json.dumps(cfg["asr"] if cfg else decide_asr(facts)))
        return 0
    if "--json" in args:
        print(json.dumps({"facts": facts, "profile": p, "config": cfg},
                         ensure_ascii=False, indent=1))
        return 0
    g = facts.get("gpu")
    print(f"platform={facts['platform']} os={facts['os']} "
          f"cores={facts['cpu_cores']}({facts['cpu_physical']}p"
          f"{' HT' if facts['cpu_hyperthread'] else ''}) "
          f"numa={facts['cpu_numa']} ram={facts['ram_gb']}G "
          f"swap={facts['swap_gb']}G disk={facts['disk']}")
    print(f"gpu={g['name'] + ' / ' + str(g['vram_gb']) + 'G' if g else 'none'}"
          + (f" arch={g['arch']}" if g and g.get("arch") else ""))
    if cfg:
        print(f"profile={cfg['profile']} engine={cfg['engine_hint']}")
        print(f"config: fa={cfg['fa']} kv={cfg['kv_k']}/{cfg['kv_v']} "
              f"parallel={cfg['parallel']} mtp={cfg['mtp']}")
        print(f"ladder: {cfg['ladder']}")
        if cfg["env"]:
            print("env: " + " ".join(f"{k}={v}" for k, v in cfg["env"].items()))
        a = cfg["asr"]
        print(f"asr: {a['model']} {a['device']}/{a['compute_type']} "
              f"beam={a['beam_size']}")
    else:
        print("profile=NONE (no match - devices.json may need a new entry)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
