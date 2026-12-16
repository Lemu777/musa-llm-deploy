#!/usr/bin/env python3
"""swarm_batch — batch-prompt a running llama-server (absorbed from
mac-swarm-autopilot swarm.py, generalized).

tasks.jsonl rows: {"id", "prompt", "system"?, "out"?, "max_tokens"?,
"temperature"?}
Results: <results>/<id>.md + results.jsonl rows {"id",ok,chars,secs,err}.
Idempotent (done ids skipped), 2 retries per failure.
Concurrency defaults to the device profile slot count via probe_device.py
(falls back to 1); --slots overrides.

Usage:
  swarm_batch.py --tasks tasks.jsonl --results results/ [--status]
                 [--endpoint URL] [--model NAME] [--slots N] [--timeout SEC]
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

SETUP = os.path.expanduser("~/.cache/gpu-llm-deploy/device.json")
LEGACY = os.path.expanduser("~/.cache/mac-swarm/setup.json")


def load_setup():
    """endpoint/model/slots from probe (profile slots), else legacy setup."""
    if os.path.exists(SETUP):
        try:
            d = json.load(open(SETUP))
            slots = (d.get("config") or {}).get("parallel", 1)
            return None, None, int(slots)
        except Exception:
            pass
    if os.path.exists(LEGACY):
        try:
            s = json.load(open(LEGACY))
            return s.get("endpoint"), s.get("model"), s.get("slots", 1)
        except Exception:
            pass
    return None, None, 1


def probe_slots():
    """Ask probe_device.py for the profile parallel (no cache file needed)."""
    here = os.path.dirname(os.path.abspath(__file__))
    probe = os.path.join(here, "probe_device.py")
    try:
        out = json.loads(os.popen(
            f"{sys.executable} {probe} --json 2>/dev/null").read() or "{}")
        return int((out.get("config") or {}).get("parallel", 1))
    except Exception:
        return 1


def call(ep, model, task, timeout):
    msgs = ([{"role": "system", "content": task["system"]}]
            if task.get("system") else []) + \
           [{"role": "user", "content": task["prompt"]}]
    body = json.dumps({"model": model, "messages": msgs, "stream": False,
                       "max_tokens": task.get("max_tokens", 4096),
                       "temperature": task.get("temperature", 0.8)}).encode()
    req = urllib.request.Request(ep.rstrip("/") + "/v1/chat/completions",
                                 data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["choices"][0]["message"]["content"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--results", default="results")
    ap.add_argument("--endpoint")
    ap.add_argument("--model")
    ap.add_argument("--slots", type=int)
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    ep0, m0, s0 = load_setup()
    ep = (a.endpoint or os.environ.get("SWARM_ENDPOINT") or ep0
          or "http://127.0.0.1:8081")
    model = a.model or os.environ.get("SWARM_MODEL") or m0 or "default"
    slots = a.slots or os.environ.get("SWARM_SLOTS") or s0 or probe_slots()

    tasks = [json.loads(l) for l in open(a.tasks, encoding="utf-8") if l.strip()]
    os.makedirs(a.results, exist_ok=True)
    rj = os.path.join(a.results, "results.jsonl")
    done = set()
    if os.path.exists(rj):
        for l in open(rj, encoding="utf-8"):
            try:
                r = json.loads(l)
                if r.get("ok"):
                    done.add(r["id"])
            except Exception:
                pass
    if a.status:
        todo = [t["id"] for t in tasks if t["id"] not in done]
        print(json.dumps({"total": len(tasks), "done": len(done),
                          "todo": len(todo), "todo_ids": todo[:20]},
                         ensure_ascii=False))
        return 0

    lock = threading.Lock()

    def run(t):
        t0, err, txt = time.time(), None, None
        for _ in range(3):
            try:
                txt = call(ep, model, t, a.timeout)
                break
            except Exception as e:
                err = str(e)[:200]
                time.sleep(5)
        ok = txt is not None and txt.strip() != ""
        if ok:
            open(os.path.join(a.results, f"{t['id']}.md"), "w",
                 encoding="utf-8").write(txt)
            if t.get("out"):
                os.makedirs(os.path.dirname(os.path.abspath(t["out"]))
                            or ".", exist_ok=True)
                open(t["out"], "w", encoding="utf-8").write(txt)
        with lock:
            open(rj, "a", encoding="utf-8").write(json.dumps(
                {"id": t["id"], "ok": ok, "chars": len(txt or ""),
                 "secs": round(time.time() - t0, 1),
                 "err": None if ok else err}, ensure_ascii=False) + "\n")
        print(("OK " if ok else "FAIL ") + t["id"], flush=True)
        return ok

    todo = [t for t in tasks if t["id"] not in done]
    print(f"swarm: {len(todo)}/{len(tasks)} todo, slots={slots}, ep={ep}",
          flush=True)
    with ThreadPoolExecutor(max_workers=max(1, slots)) as ex:
        futures = [ex.submit(run, t) for t in todo]
    n_ok = sum(f.result() for f in futures)
    print(json.dumps({"done_ok": n_ok, "done_fail": len(todo) - n_ok},
                     ensure_ascii=False))
    return 0 if n_ok == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
