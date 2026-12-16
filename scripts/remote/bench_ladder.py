#!/usr/bin/env python3
"""bench_ladder — ladder-load the host, find the throughput saturation point.

Absorbed from hw-maximizer: saturation != maxing every core; it means keeping
the BOTTLENECK resource saturated. Efficiency < 75% = jitter zone (context
switching / lock contention / bandwidth fights) - more concurrency there is
NEGATIVE. Concurrency knobs (serve.sh --parallel, swarm slots) should come
from this measurement, not guesswork.

Two modes:
  1) builtin (default): calibrated fixed-work processes at 1/2/4/8... jobs.
  2) strong-scale (--cmd): real command template with {n} -> concurrency rung,
     reports speedup vs 1 concurrent job.

Usage:
  bench_ladder.py
  bench_ladder.py --max 32 --json
  bench_ladder.py --cmd "python3 swarm_batch.py --slots {n} ..." --max 8
"""
import argparse
import json
import subprocess
import sys
import threading
import time

WORKER = (
    "import math,sys\n"
    "n=int(sys.argv[1])\n"
    "s=0.0\n"
    "for i in range(n):\n"
    "    s += math.sqrt(i) * 1.0000001\n"
    "print(f'{s:.6f}')\n"
)


def run_unit(n):
    subprocess.run([sys.executable, "-c", WORKER, str(n)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)


def timed_round(fn, k):
    t0 = time.perf_counter()
    ths = [threading.Thread(target=fn) for _ in range(k)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return time.perf_counter() - t0


def calibrate(target=0.9):
    n = 300_000
    for _ in range(3):
        t = timed_round(lambda: run_unit(n), 1)
        if t <= 0:
            break
        n = max(50_000, int(n * target / t))
    return n


def ladder(max_jobs):
    ks, k = [], 1
    while k <= max_jobs:
        ks.append(k)
        k *= 2
    if ks and ks[-1] != max_jobs:
        ks.append(max_jobs)
    return ks or [1]


def efficiency_verdict(rows):
    """First rung below 75% efficiency -> saturation is the previous rung."""
    sat = None
    for i, r in enumerate(rows):
        if r["efficiency"] < 0.75 and i > 0:
            sat = rows[i - 1]["jobs"]
            break
    return sat if sat is not None else rows[-1]["jobs"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=0,
                    help="max concurrency rung (default = logical cores)")
    ap.add_argument("--cmd", default="",
                    help="real command template; {n} becomes the rung")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        import os
        logical = os.cpu_count() or 1
    except Exception:
        logical = 1
    max_jobs = a.max or logical

    if a.cmd:
        mode, base = "strong-scale", None
        rows = []
        for k in ladder(max_jobs):
            cmd = a.cmd.replace("{n}", str(k))
            t0 = time.perf_counter()
            subprocess.run(cmd, shell=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            t = time.perf_counter() - t0
            if base is None:
                base = t
            speedup = (base / t) if t > 0 else 0.0
            rows.append({"jobs": k, "wall_s": round(t, 3),
                         "speedup": round(speedup, 2),
                         "efficiency": round(speedup / k, 3) if k else 0})
    else:
        mode = "builtin"
        n = calibrate()
        rows = []
        for k in ladder(max_jobs):
            t = timed_round(lambda: run_unit(n), k)
            tp = k / t if t > 0 else 0
            rows.append({"jobs": k, "wall_s": round(t, 3),
                         "throughput": round(tp, 3), "unit_work": n})
        t1 = rows[0]["throughput"] or 1
        for r in rows:
            r["speedup"] = round(r["throughput"] / t1, 2)
            r["efficiency"] = round(r["speedup"] / r["jobs"], 3)

    sat = efficiency_verdict(rows)
    result = {"mode": mode, "rows": rows, "saturation_jobs": sat,
              "max_jobs": max_jobs,
              "note": "saturation not reached; raise --max" if sat == max_jobs else ""}
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    print(f"mode={mode}  max_jobs={max_jobs}")
    if mode == "builtin":
        print(f"{'jobs':>5} {'wall_s':>8} {'throughput':>11} "
              f"{'speedup':>8} {'eff':>6}")
    else:
        print(f"{'jobs':>5} {'wall_s':>8} {'speedup':>8} {'eff':>6}")
    for r in rows:
        line = f"{r['jobs']:>5} {r['wall_s']:>8.3f}"
        if mode == "builtin":
            line += f" {r['throughput']:>11.3f}"
        line += f" {r.get('speedup', 0):>8.2f} {r['efficiency']*100:>5.0f}%"
        print(line)
    print(f"\nsaturation_jobs={sat}   <- beyond this rung, more concurrency loses")
    if result["note"]:
        print(f"note: {result['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
