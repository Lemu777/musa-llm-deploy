---
name: musa-llm-deploy
description: "One-command deployment of LLMs on Moore Threads MTT S4000 (MUSA), CUDA and macOS GPU servers from just an SSH account: pre-flight model-architecture check BEFORE renting (zero cost), cardless-mode prep, boot autostart, public OpenAI+Claude compatible API, frp/ssh tunnel when no public IP. Engine ladder: stock ollama-musa prebuilt for old archs; llama.cpp-master MUSA compile track (cardless) for qwen4exp/qwen3next; stock ollama >=v0.40 for CUDA/macOS. Invoke when user asks to deploy/run any GGUF LLM on a rented GPU box, wants boot-auto API service, or asks to cut GPU rental cost."
---

# musa-llm-deploy · MUSA GPU 一键部署 Qwen4-35B-A3B-Uncensored

## 何时用

- 用户提供 SSH（host/port/密码），要把 **qwen4-35b-a3b-uncensored 的 Q4 量化版**部署成**开机自启、公网可调**的服务（OpenAI 与 Claude 两种 API 兼容）。
- 租的是按时计费 GPU 实例（如 AutoDL/seetacloud + MTT S4000），想**先在无卡模式把一切准备好**（下载 36GB 模型 + 121MB 引擎，全程零编译），切有卡后直接起服务。
- 机器没有公网 IP：用户会再给一台有公网的服务器做 `ssh -R` 内网穿透，或提供 frp 参数。

## 引擎矩阵（2026-12 定稿，证据见 references/PLAN.md）

| 平台 | 引擎 | qwen4exp/qwen3next | 获取 |
| --- | --- | --- | --- |
| MUSA S4000 | `ollama-musa v0.11.7`（stock 预编译） | ✗（旧架构 only：qwen2/3/3moe 等） | fetch_ollama.sh / install_runtime.sh |
| MUSA S4000 | `llama.cpp master -DGGML_MUSA=1`（编译轨） | ✓ 原生支持（含 indexer/PLE 全套 KV） | build_musa.sh，**无卡模式编译（CPU 计费）** |
| CUDA Linux | `ollama v0.40.22` 官方包 | ✓（libllama.so 已验证含 qwen4exp） | install_runtime.sh，免编译 |
| macOS | `ollama darwin v0.40.22` | ✓ 同核 Metal | install_runtime.sh，免编译 |

- 网关 `claude_proxy.py` 同时讲 OpenAI 和 Anthropic 两种方言，并把任意客户端 model 名改写为引擎注册名（客户端发 "claude-sonnet" 也能命中）。

## 性能极致化（v3.1，借鉴 Strata）
- llama.cpp 编译轨启动自动走**阶梯**：ctx 262144 起步、KV K-量化 q8_0（KV 显存减半 → 同显存约翻倍上下文）、GGUF 自带 NextN 头时自动 MTP 自投机（`--spec-type draft-mtp`）、`--parallel 4` 并发槽；任一档启动失败自动降档（fa on→off、q8_0→f16、ctx 减半），永不硬失败。`LLAMA_CTX_MAX` / `LLAMA_PARALLEL` / `MTP=0` 可调。
- 有卡一键调优：`bash scripts/bench_tune.sh`（llama-bench 扫 fa×KV量化×batch，tg 优先选优）→ 写 `state.json tuned.*` → 重启自动采纳。
- 预检：`python3 scripts/remote/check_arch.py --has-mtp <model.gguf>`（exit 0=有 MTP 头）。
- `STRATA=1 bash scripts/build_musa.sh` = 实验轨（Strata fork 的 CUDA kernel 机械 musify，未实测；失败自动回退主线）。
- 引擎历史坑：主线 llama.cpp 在 MUSA 5.2.0 老版本上启动即崩（softmax >48KB smem）——新 master 未验证，有卡首启务必留日志（serve.sh 已内置 ctx 阶梯降级）。

## 需要向用户收集的信息

1. GPU 服务器 SSH：host、port、user、password（必需）。**实例重置后端口会变，以控制台最新复制为准**。
2. 当前实例是**有卡还是无卡**（决定跑 prepare 还是 serve；拿不准就先跑 prepare，它对两种模式都安全）。
3. 公网暴露方式：平台端口映射（AutoDL/seetacloud 自定义服务，默认）/ 另一台服务器 ssh -R / frp 参数。
4. 可选：`PROXY_KEY`（API 鉴权）、`FRPS_ADDR/FRPS_TOKEN`（frp 模式）。

## 操作流（agent 按此执行）

```bash
# ⓪ 租卡前（本地/沙箱，0 元）：模型架构预检 —— 不通过禁止租有卡实例
python3 scripts/remote/check_arch.py --finger <hf-repo-id> [file.gguf]
#   exit 0 = stock 引擎可跑 / exit 3 = 引擎阶梯（看 SKILL 上方矩阵定路线）

# ① 无卡模式：全量准备 + （新架构时）零 GPU 费编译
bash scripts/deploy.sh <host> <port> <user> <pass> prepare
bash scripts/deploy.sh <host> <port> <user> <pass> run scripts/build_musa.sh     # 仅 qwen4exp/qwen3next 需要

# ② 用户切有卡模式（或重启开机自动触发）后：
bash scripts/deploy.sh <host> <port> <user> <pass> serve            # 平台映射模式
bash scripts/deploy.sh <host> <port> <user> <pass> serve sshr <中转host> <中转port> <中转user> <中转pass> [rport]
#   或 frp（先在远程机 export FRPS_ADDR/FRPS_TOKEN/FRPS_RPORT，或写入远端 $ROOT/frps.env）
bash scripts/deploy.sh <host> <port> <user> <pass> status           # 随时看状态
# 沙箱/CI 无直连外网时：export SSH_PROXY_CMD="python3 http_connect.py %h %p"
```

- prepare：aiohttp（sjtu 源）→ sshpass/frpc 预装 → swap → 模型（16 路分块断点续传，单文件 GGUF 优先）→ **fetch_ollama.sh（121MB 官方引擎，tar 完整性校验）** → @reboot cron + 提醒控制台开机脚本。幂等可断点续跑。
- serve 全链（有卡后约 3 分钟，无编译）：验卡 → 引擎就位（缺则补拉）→ ollama serve :8081 → GGUF 零拷贝导入为 `qwen4u`（rename 进 blob + 写 manifest，不复制 36GB）→ 预热载卡 → claude_proxy :8082（双方言 + 模型名改写）→ 隧道 → 双 API 冒烟 → `state=serving`。
- **开机自启双保险**：`@reboot` cron + 提醒用户在平台控制台把开机脚本设为 `bash /root/autodl-tmp/qwen-deploy/onboot.sh`（cron 在部分容器里不生效，平台脚本才是保底）。

## 文件与状态

- 远端根目录 `/root/autodl-tmp/qwen-deploy/`：`scripts/`（上传的脚本）、`models/`（GGUF + ollama blob/manifest）、`ollama/`（官方引擎）、`logs/`、`frps.env`（隧道与密钥）、`state.json`（phase: building→prepared→ready→serving + engine/ollama_ok 等子状态）。
- 幂等原则：每步先查产物（文件大小/tar 完整性/二进制存在/pgrep），已完成即跳过；任何脚本可安全重跑。
- 复用：`pack_runtime.sh` 打包引擎+脚本（约 300MB），新实例解包即用，跳过下载与一切编译。

## 坑清单（完整 18 条见 references/lessons.md；此处仅最高频 5 条）

1. **架构预检必须先于租卡**：`check_arch.py --finger` 只拉 GGUF 头 16MB（HTTP Range），秒判引擎兼容性；u32 超参 kv 是 llama.cpp 标准，勿误判。
2. **实例重置 = 新 SSH 端口**：连不上先 `status` 看指纹（hostname/uptime），别急着诊断 GPU。
3. **`/dev/musa*` 缺失 ≠ 无卡**：MUSA 5.2-server 计算走 `/dev/mtgpu.N`；判据链 mx-smi → lspci → 引擎发现。
4. **ssh 一行命令 `pkill -f` 会自杀**（匹配到自身 cmdline）：用 `pkill -x` 或 `[s]` 括号技巧。
5. **ollama manifest 三要点**（零拷贝导入）：registry.ollama.ai 目录 / diff_ids 数组 / config.size 精确。或干脆绕开——llama-server 直连 GGUF。

6. **下载完成看 tar 完整性不看字节数**：镜像站错误页/416 伪装成功；`delta=0`≠失败；`tar tzf` 通过即完整。
7. **沙箱/CI 出网受限**：ssh 走 `SSH_PROXY_CMD`；下载一律镜像矩阵（hf-mirror / ghfast.top / sjtu pip 源）；长任务必须 nohup+落盘日志+轮询 state.json，勿裸跑等 stdout。
8. 平台隧道模式公网只映射 6006 → 两种 API 都走 6006；sshr/frp 模式直转 8082。MUSA 不是 CUDA：mx-smi 代替 nvidia-smi；GGUF 单文件优先，双分片 `-m` 指向第一分片。
9. **客户端 model 名五花八门**（桌面 Claude 拼出 /v1/v1/messages 路径）：网关改写 model → 引擎注册名，路径三变体全收。
10. **出网封非常用端口**：frps 控制端口用 443（7000 会 i/o timeout）；`frps.env` 落数据盘 + `set -a` 传导。

## 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `PROXY_KEY` | 空（不鉴权） | 代理层鉴权，客户端以 `x-api-key` 或 Bearer 携带 |
| `ENGINE` | ollama | ollama（stock 预编译）/ llama（llama.cpp master 编译轨，qwen4exp 用） |
| `OLLAMA_MODEL` | qwen4u | 引擎内注册的模型名（网关改写目标） |
| `OLLAMA_TGZ_URL` | - | 引擎包自定义下载地址（镜像兜底优先用） |
| `LLAMA_FALLBACK` | 0 | prepare 阶段改为尝试 llama.cpp 编译（默认不编） |
| `LLAMA_API_KEY` | 空 | llama-server 原生 `--api-key`（仅 ENGINE=llama） |
| `TUNNEL_MODE` | platform | platform / sshr / frp |
| `SSH_PROXY_CMD` | - | 本地 ssh 走 HTTP CONNECT 助手（沙箱环境） |
| `PREP_JOBS` / `DL_PARTS` | 2 / 16 | 无卡编译并行度 / 下载分块数 |
| `HF_MIRROR` | AtomicChat GGUF 仓库 | 模型下载基址（Q4_K_M） |
| `FRPS_ADDR/FRPS_TOKEN/FRPS_PORT/FRPS_RPORT` | - | frp 服务端参数 |

## API 形态（同一公网入口）

```bash
curl <public>/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen","messages":[{"role":"user","content":"hi"}]}'   # model 名任意，网关改写
curl <public>/v1/messages -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"claude-3-5-sonnet","max_tokens":256,"messages":[{"role":"user","content":"hi"}]}'
curl <public>/health
```

Claude 翻译层（`scripts/remote/claude_proxy.py`）支持流式 SSE 双向转换、`/v1/messages/count_tokens`、路径三变体、模型名改写（`UPSTREAM_MODEL`）；转换函数为纯函数，`tests/test_claude_proxy.py` 覆盖。
