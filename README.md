# musa-llm-deploy

One-command deployment of **Qwen4-35B-A3B-Uncensored (Q4_K_M GGUF)** on Moore Threads **MTT S4000 (MUSA)** GPU servers — from nothing but an SSH account. Boot-autostart, and a **single public endpoint speaking both OpenAI and Anthropic/Claude API dialects**.

```
public ──► :6006  claude_proxy ─── /v1/messages (+count_tokens) ── translate ──┐
        └─        (one port,      └── /v1/chat/completions, /v1/models ─ pass ─┼──► 127.0.0.1:8081
          both dialects)                                                       │    llama-server
                                                                               │    GGML_MUSA · -ngl 999
                                                                               │    ctx 64k→16k auto-degrade
                                                                               ▼
                                                                        MTT S4000 · 48GB MUSA
```

## Why this exists

Rented MUSA boxes (e.g. AutoDL + MTT S4000) bill per hour **only when the GPU is attached**. The cardless mode (~0.5 CPU core, no GPU, hard 2GB cgroup) costs almost nothing — so this repo moves everything cheap into cardless mode:

| Phase | Mode | What happens |
| --- | --- | --- |
| `prepare` | cardless (cheap) | deps via SJTU mirror → 38.6GB model, 16-way chunked resume download (~72 min) → clone llama.cpp → attempt `-j2` MUSA build (OOM is expected & handled) → install boot autostart |
| `serve` | carded (expensive) | verify GPU (`mx-smi`) → finish build at `-j8` if cardless OOM'd → llama-server with largest context that fits (auto-degrade 64k→48k→32k→16k on OOM) → claude_proxy → tunnel → smoke-test both APIs |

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
```

## Autostart

`prepare` installs `@reboot` cron **and** prints the platform boot-script line to paste into your provider console:

```
bash /root/autodl-tmp/qwen-deploy/onboot.sh
```

On every carded boot: build if needed → largest-context server → proxy → tunnel → smoke test. In cardless boots it exits cleanly after the GPU check.

## Public endpoint (no public IP? still fine)

| Mode | How | Result |
| --- | --- | --- |
| `platform` (default) | provider console port-maps **6006** (AutoDL: 自定义服务) | one URL, both dialects |
| `sshr` | reverse tunnel through **another server you own** (`ssh -R`, auto-reconnect loop) | `http://<relay>:<rport>` |
| `frp` | needs `FRPS_ADDR` / `FRPS_TOKEN` / `FRPS_RPORT`; downloads frpc via mirror | `http://<frps>:<rport>` |

```bash
# OpenAI dialect
curl <public>/v1/chat/completions -d '{"model":"qwen","messages":[{"role":"user","content":"hi"}]}' \
  -H 'Content-Type: application/json'
# Claude dialect (Anthropic SDK / Claude Code compatible, streaming included)
curl <public>/v1/messages -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"qwen","max_tokens":256,"stream":true,"messages":[{"role":"user","content":"hi"}]}' \
  -H 'Content-Type: application/json'
```

Set `PROXY_KEY` to require `x-api-key: <key>` / `Authorization: Bearer <key>` on every request.

## What gets installed remotely

Under `/root/autodl-tmp/qwen-deploy/`: `scripts/` (uploaded), `models/` (Q4_K_M split GGUF ×2, from `AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF` via hf-mirror), `llama.cpp/` (official `GGML_MUSA=1` build), `logs/`, `state.json`, `onboot.sh`.

Engine notes: llama.cpp MUSA backend (MTT S4000 supported), `-ngl 999`, KV f16, `--parallel 4`, `-fa off`, context auto-degrade loop; claude_proxy is a single-file aiohttp app — its translation core (stream + non-stream) is covered by `pytest tests/` (11 cases).

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| prepare exits fast with `cgroup mem: 2G` line | cardless mode is working as designed; build failure at `-j2` lands in `state.json` as `building`, finished on first carded boot |
| `no MUSA GPU visible` from serve | you're in cardless mode; attach the GPU |
| ctx dropped to 16k in logs | VRAM guard rail; expect ~9GB free with 38.6GB weights on 48GB |
| frp download fails | set `FRPC_URL` to a reachable mirror |
| cron `@reboot` didn't fire | container has no cron daemon — use the platform boot-script field (onboot prints the exact line) |

## License

MIT. Model weights: [AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF](https://huggingface.co/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF) — check its model card for terms before any use.
