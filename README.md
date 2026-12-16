# musa-llm-deploy

One-command deployment of **Qwen4-35B-A3B-Uncensored (Q4_K_M GGUF)** on Moore Threads **MTT S4000 (MUSA)**, **CUDA** and **macOS** GPU machines — from nothing but an SSH account. Boot-autostart, and a **single public endpoint speaking both OpenAI and Anthropic/Claude API dialects**.

**Start here:** `references/PLAN.md` (engine × platform matrix, execution playbook, cost guardrails) and `references/lessons.md` (18 field-tested lessons). Pre-flight BEFORE renting any GPU: `python3 scripts/remote/check_arch.py --finger <hf-repo>`.

**Cross-platform runtime package:** `bash scripts/install_runtime.sh` auto-detects the platform (MUSA / CUDA / macOS) and installs the matching prebuilt engine — each component fetched via a 3-source ladder (local cache → this repo's **v3.0.0 Release assets** → official upstream → ghfast.top fallback), every source rejected unless its **sha256 matches the final artifact** (see `scripts/manifests/*.env`). Zero compile on CUDA/macOS (ollama v0.40.22, qwen4exp verified); MUSA new-arch models take the cardless compile track (`scripts/remote/build_musa.sh`).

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

## Performance (v3.1, Strata-inspired)

The `ENGINE=llama` track starts through a **degrading perf ladder**: 256K context first, KV cache K-quantized to q8_0 (half the KV VRAM ≈ ~2x context per GiB on this 1M-ctx model), native MTP self-speculation via `--spec-type draft-mtp` when the GGUF embeds a NextN head (`check_arch.py --has-mtp`), `--parallel 4` slots. Every startup failure drops one rung (fa on → off, q8_0 → f16, ctx halved) — it never hard-fails. One-shot on-card tuning: `bash scripts/bench_tune.sh` scans fa × KV-quant × batch with llama-bench and writes the winner to `state.json tuned.*`, adopted automatically on next start. `build_musa.sh STRATA=1` is an experimental track (Strata fork's CUDA kernels mechanically musified; unverified, auto-falls-back to mainline).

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
