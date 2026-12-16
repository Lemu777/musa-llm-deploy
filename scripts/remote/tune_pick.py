#!/usr/bin/env python3
"""Pick the fastest config from llama-bench `-o csv` output -> state.json tuned.*

Metric: decode (tg*) t/s first, prompt (pp*) t/s tie-break. One CSV may hold
several tables (one header per llama-bench invocation); columns only appear
when they differ from llama-bench defaults (fa=1, ctk/ctv=f16, b=2048, ub=512).
"""
import json
import os
import sys
import time

DEF = {"fa": "1", "ctk": "f16", "ctv": "f16", "b": "2048", "ub": "512"}
COLS = {"fa": ("fa",), "ctk": ("ctk", "type_k"), "ctv": ("ctv", "type_v"),
        "b": ("n_batch", "batch-size", "b"), "ub": ("n_ubatch", "ubatch-size", "ub")}
TUNED = ("fa", "ctk", "ctv", "b", "ub")


def rows(path):
    header = None
    for line in open(path):
        cells = [c.strip() for c in line.strip().split(",")]
        if not any(cells):
            continue
        if "test" in cells and "t/s" in cells:
            header = cells
            continue
        if header:
            yield dict(zip(header, cells))


def val(r, key):
    for col in COLS[key]:
        if col in r:
            return r[col]
    return DEF[key]


def num_ts(r):
    return float(r["t/s"].split()[0])


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: tune_pick.py <bench.csv> <state.json>")
    rs = list(rows(sys.argv[1]))
    tg = [r for r in rs if r.get("test", "").startswith("tg")]
    pp = [r for r in rs if r.get("test", "").startswith("pp")]
    if not tg or not pp:
        sys.exit("FATAL: bench CSV lacks tg or pp rows (all configs failed?)")
    best_tg, best_pp = max(tg, key=num_ts), max(pp, key=num_ts)
    st = json.load(open(sys.argv[2])) if os.path.exists(sys.argv[2]) else {}
    for k in TUNED:
        st[f"tuned.{k}"] = val(best_tg, k)
    st["tuned.tg_ts"] = num_ts(best_tg)
    st["tuned.pp_ts"] = num_ts(best_pp)
    st["tuned.at"] = time.strftime("%F %T")
    json.dump(st, open(sys.argv[2], "w"), indent=1)
    print(f"[tune] BEST fa={st['tuned.fa']} ctk={st['tuned.ctk']} ctv={st['tuned.ctv']} "
          f"b={st['tuned.b']} ub={st['tuned.ub']} tg={st['tuned.tg_ts']} t/s "
          f"pp={st['tuned.pp_ts']} t/s -> tuned.*")


if __name__ == "__main__":
    main()
