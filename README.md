# gpu-llm-deploy (formerly musa-llm-deploy)

One-command deployment of GGUF LLMs on **any** GPU host — AMD Strix Halo/Point (AI Max), NVIDIA Tesla/GeForce (V100 / P40 / T4 / A10 / A100 / L4 / L40S / RTX), Apple M-series (Metal), Moore Threads MTT S4000 (MUSA), or plain CPU — from nothing but an SSH account. **Device profiles** (v4) prefill the community-optimal config per device; boot-autostart; a **single public endpoint speaking both OpenAI and Anthropic/Claude API dialects**. Optional absorbed capabilities: local ASR transcription, swarm batch prompting, saturation benchmarking, split-volume asset hosting, Hiksemi (海康智存) share fetching with a 12-pack capability registry.

**Start here:** `references/PLAN.md` (engine × platform matrix, execution playbook, cost guardrails) and `references/lessons.md` (18 field-tested lessons). Pre-flight BEFORE renting any GPU:

```bash
python3 scripts/remote/check_arch.py --finger <hf-repo>                 # engine compatibility, 16MB fetch
python3 scripts/remote/check_arch.py --kv-budget <free_gb> <hf-repo>    # max affordable ctx (256k? 1M?)
python3 scripts/remote/probe_device.py                                  # this machine -> profile -> config
```

**Device profiles** (`scripts/manifests/devices.json`, ~16 entries — the single source of truth): per-device community-optimal fa / KV-quant / MTP / parallel / batch / threads / Vulkan env, e.g. Strix Halo 128G runs `fa on + KV q8_0/q8_0 + parallel 1 (QSA pool) + b2048/ub1024 + 7× GGML_VK_*`, V100/P40 stay `fa off + KV f16` (no Volta/Pascal FA2 kernels), Apple M1 starts `fa off`, Apple M2-M5 `fa on + KV q8_0`. Match order is curated; unknown hardware falls back to safe generic profiles. The MUSA deploy line and `scripts/manifests/*.env` runtime hosting (3-source sha256 ladder: local cache → this repo's **Release assets** → official upstream → ghfast.top) carry over unchanged from v3.

```
public ──► :6006  claude_proxy ─── /v1/messages (+count_tokens) ── translate ─┐
        └─        (one port,      └── /v1/chat/completions, /v1/models ─ pass ┼──► 127.0.0.1:8081
          both dialects,          model names rewritten to "qwen4u")          │    ollama-musa v0.11.7
          3 path variants)                                                    │    official patched runner
                                                                              ▼
                                                                       MTT S4000 · 48GB MUSA
```

## Why this exists

Rented MUSA boxes (e.g. AutoDL/seetacloud + MTT S4000) bill per hour **only when the GPU is attached**. The cardless mode (~0.5 CPU core, no GPU, hard 2GB cgroup) costs almost nothing — so this repo moves everything cheap into cardless mode:

| Phase | Mode | What happens |
| --- | --- | --- |
| `prepare` | cardless (cheap) | deps via SJTU mirror → 36GB model, 16-way chunked resume download → **ollama-musa official prebuilt (121MB, tar-verified, zero compile)** → install boot autostart. ~40 min total |
| `serve` | carded (expensive) | verify GPU (`mx-smi`) → ollama :8081 → zero-copy GGUF import as `qwen4u` (rename into blob store + manifest, no 36GB copy) → claude_proxy :8082 → tunnel → smoke-test both APIs. **~3 min, no compilation** |

## Why ollama and not llama.cpp

Mainline llama.cpp **compiles fine on MUSA 5.2.0 but its server crashes at startup**: the softmax kernel requests >48KB of dynamic shared memory, which the S4000 driver rejects. Patching it is a rabbit hole. MooreThreads ships an official patched runtime instead — `ollama-musa v0.11.7`, a 121MB tarball with the full `musa_v4` runner, verified in production on this exact image. The legacy `ENGINE=llama` path is kept for experiments only (`LLAMA_FALLBACK=1` in prepare skips the wasted cardless build).

## Performance (v3.1 ladder × v4 device profiles)

The `ENGINE=llama` track starts through a **degrading perf ladder**: rungs are prefilled from the matched **device profile** (`probe_device.py --serve` → `DEV_LADDER`, `DEV_PARALLEL`, batch/threads/Vulkan-env), each rung is `ctx:fa:ctk:ctv:spec`, and the final rung is always the safe fallback (fa off, KV f16, no MTP) — it never hard-fails. `bench_tune.sh` scans fa × KV-quant × batch with llama-bench; its measured `tuned.*` overrides the static profile on every rung. `check_arch.py --kv-budget` answers "can this box hold 256k/1M context" before any money is spent.

### Absorbed capabilities (v4)

| Capability | From | Command |
| --- | --- | --- |
| Local ASR transcription (txt/srt/json + measured RTF, zh initial-prompt, VAD on, CPU-first-class) | [asr-pro](https://github.com/Lemu777/asr-pro) | `bash scripts/install_asr.sh && python3 scripts/remote/asr_transcribe.py <audio...> --lang zh` |
| Swarm batch prompting (idempotent, retry, concurrency = profile slots) | mac-swarm-autopilot | `python3 scripts/remote/swarm_batch.py --tasks tasks.jsonl --results results/` |
| Saturation-point benchmark (efficiency <75% = oversubscribed) | [hw-maximizer-skill](https://github.com/Lemu777/hw-maximizer-skill) | `python3 scripts/remote/bench_ladder.py [--cmd "... {n}" --max 8]` |
| Split-volume asset hosting (2G volumes + sha256 manifest, GitHub Release) | v4 | `bash scripts/pack_assets.sh pack <dir> <prefix>` / `join` |
| Hiksemi share fetch (zero-browser: mint/get_list/Range-resume + packs.json registry of 12 packs: LLM/OCR/TTS/image/video/music/detection) | 海康智存 share-A9Y9PZ protocol reverse-engineering | `python3 scripts/hiksemi_fetch.py --share A9Y9PZ --pass 5807 --list` / `--dest packs/ --pack GLM-OCR [--sha256 SHA256SUMS]` |
| packs zero-disk hosting to GitHub (Hiksemi→stream→tar→zstd frames→≤1.5G volumes→Release `packs`; frame-level checkpoint resume; state in `.wip/gh-host/`) | v4.2 | `GH_TOKEN=… python3 scripts/gh_host.py --pack GLM-OCR --manifest [--dry-run]` |
| one-command pack setup on any machine (asset resolve via token/HTML, fetch, sha256 verify, rejoin, print per-model launch cmd) | v4.2 | `bash scripts/pack_setup.sh --list` / `bash scripts/pack_setup.sh GLM-OCR [dest]` |
| Huge HF-repo hosting to GitHub (`--hf-repo owner/name`: anonymous hf-mirror resolve, parallel range fetch, same zero-disk pipeline; e.g. 1009.5GB Kimi-K3-Uncensored in 649 volumes) | v4.2.1 | `GH_TOKEN=… python3 scripts/gh_host.py --pack Kimi-K3-Uncensored --hf-repo Blackfrost-AI/KIMI-K3-Q2_K-GGUF-ABLITERATED --manifest` |

Everything is **idempotent and resumable**, tracked in `state.json` (`building → prepared → ready → serving`): kill it, reboot it, re-run it — finished steps are skipped.

## Quickstart

```bash
git clone https://github.com/Lemu777/musa-llm-deploy.git
cd musa-llm-deploy
sudo apt install sshpass   # local only

# 1) cardless: full preparation (safe to run before the GPU is even attached)
bash scripts/deploy.sh <host> <port> <user> <pass> prepare

# 2) switch to carded (or just reboot — onboot.sh does this automatically):
bash scripts/deploy.sh <host> <port> <user> <pass> serve                # platform port-map
bash scripts/deploy.sh <host> <port> <user> <pass> serve sshr <relay-host> <relay-port> <relay-user> <relay-pass> [rport]
bash scripts/deploy.sh <host> <port> <user> <pass> status
# sandboxed/CI box without direct egress? route ssh through a CONNECT helper:
#   export SSH_PROXY_CMD="python3 http_connect.py %h %p"
```

## Autostart

`prepare` installs `@reboot` cron **and** prints the platform boot-script line to paste into your provider console:

```
bash /root/autodl-tmp/qwen-deploy/onboot.sh
```

On every carded boot: fetch engine if missing → import model → proxy → tunnel → smoke test. In cardless boots it exits cleanly after the GPU check.

## Public endpoint (no public IP? still fine)

| Mode | How | Result |
| --- | --- | --- |
| `platform` (default) | provider console port-maps **6006** (AutoDL: 自定义服务) | one URL, both dialects |
| `sshr` | reverse tunnel through **another server you own** (`ssh -R`, auto-reconnect loop) | `http://<relay>:<rport>` |
| `frp` | needs `FRPS_ADDR` / `FRPS_TOKEN` / `FRPS_RPORT`; downloads frpc via mirror | `http://<frps>:<rport>` |

```bash
# OpenAI dialect — any model name works (gateway rewrites it to qwen4u)
curl <public>/v1/chat/completions -d '{"model":"qwen","messages":[{"role":"user","content":"hi"}]}' \
  -H 'Content-Type: application/json'
# Claude dialect (Anthropic SDK / Claude Code compatible, streaming included)
curl <public>/v1/messages -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"claude-3-5-sonnet","max_tokens":256,"stream":true,"messages":[{"role":"user","content":"hi"}]}' \
  -H 'Content-Type: application/json'
```

Set `PROXY_KEY` to require `x-api-key: <key>` / `Authorization: Bearer <key>` on every request.

## What gets installed remotely

Under `/root/autodl-tmp/qwen-deploy/`: `scripts/` (uploaded), `models/` (Q4_K_M GGUF from `AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF` via hf-mirror + ollama blob/manifest hardlink), `ollama/` (official patched engine), `logs/`, `frps.env`, `state.json`, `onboot.sh`.

`pack_runtime.sh` bundles engine + scripts (~300MB) for reuse on a fresh instance — skips download and all compilation.

claude_proxy is a single-file aiohttp app: stream + non-stream translation, `/v1/messages/count_tokens`, three path variants (`/messages`, `/v1/messages`, `/v1/v1/messages` — desktop Claude shells disagree on prefixes), and model-name aliasing (`UPSTREAM_MODEL`). Covered by `pytest tests/` (13 cases).

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `no MUSA GPU visible` but console says carded | **instance was reset → new SSH port; you're hitting the recycled old container.** Re-copy the ssh command from the console; compare `hostname` in `status` output |
| engine download "stuck" at N bytes | it may already be complete — mirrors return 416 (range exhausted) when done; completion is judged by `tar tzf`, not byte count |
| `pkill` inside an ssh one-liner kills your session | pattern matched the invoking shell itself; use `pkill -x <exact name>` |
| prepare exits fast with `cgroup mem: 2G` line | cardless mode working as designed; downloads continue chunked |
| frp download fails | set `FRPC_URL` to a reachable mirror |
| cron `@reboot` didn't fire | container has no cron daemon — use the platform boot-script field (onboot prints the exact line) |
| client 404s on model name | gateway aliases models to `qwen4u` automatically; set `UPSTREAM_MODEL` to change the target |

## License

MIT. Model weights: [AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF](https://huggingface.co/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF) — check its model card for terms before any use.
