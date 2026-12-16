"""tune_pick.py: multi-section llama-bench CSV -> state.json tuned.* winner."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "remote" / "tune_pick.py"

# two sections: fa=1 q8_0/q8_0 and fa=0 q8_0/f16 — second has faster tg
CSV = """model,size,params,backend,ngl,fa,type_k,type_v,test,t/s
m,1G,1B,CPU,0,1,q8_0,q8_0,pp512,100.00 +/- 1.00
m,1G,1B,CPU,0,1,q8_0,q8_0,tg128,20.00 +/- 0.50
model,size,params,backend,ngl,fa,type_k,type_v,test,t/s
m,1G,1B,CPU,0,0,q8_0,f16,pp512,90.00 +/- 1.00
m,1G,1B,CPU,0,0,q8_0,f16,tg128,25.50 +/- 0.40
"""


def test_pick_writes_tuned(tmp_path):
    c, s = tmp_path / "b.csv", tmp_path / "s.json"
    c.write_text(CSV)
    r = subprocess.run([sys.executable, str(SCRIPT), str(c), str(s)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    d = json.loads(s.read_text())
    assert d["tuned.fa"] == "0"      # faster tg config wins
    assert d["tuned.ctk"] == "q8_0"
    assert d["tuned.ctv"] == "f16"
    assert d["tuned.b"] == "2048"    # column absent -> default
    assert d["tuned.tg_ts"] == 25.5
    assert d["tuned.pp_ts"] == 100.0


def test_pick_rejects_empty(tmp_path):
    c, s = tmp_path / "b.csv", tmp_path / "s.json"
    c.write_text("")
    r = subprocess.run([sys.executable, str(SCRIPT), str(c), str(s)],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "tg or pp" in (r.stderr + r.stdout)
