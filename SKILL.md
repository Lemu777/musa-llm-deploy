---
name: musa-llm-deploy
description: "One-command deployment of Qwen4-35B-A3B-Uncensored Q4_K_M on Moore Threads MTT S4000 (MUSA) GPU servers from just an SSH account: cardless-mode prep to save money, boot autostart, public OpenAI+Claude compatible API, frp/ssh reverse tunnel when no public IP. Default engine is MooreThreads' official ollama-musa prebuilt (mainline llama.cpp crashes on MUSA 5.2.0). Invoke when user asks to deploy/run Qwen uncensored or any LLM on a rented MUSA/GPU box, wants boot-auto API service, or asks to cut GPU rental cost by preparing in cardless mode."
---

# musa-llm-deploy · MUSA GPU 一键部署 Qwen4-35B-A3B-Uncensored

## 何时用

- 用户提供 SSH（host/port/密码），要把 **qwen4-35b-a3b-uncensored 的 Q4 量化版**部署成**开机自启、公网可调**的服务（OpenAI 与 Claude 两种 API 兼容）。
- 租的是按时计费 GPU 实例（如 AutoDL/seetacloud + MTT S4000），想**先在无卡模式把一切准备好**（下载 36GB 模型 + 121MB 引擎，全程零编译），切有卡后直接起服务。
- 机器没有公网 IP：用户会再给一台有公网的服务器做 `ssh -R` 内网穿透，或提供 frp 参数。

## 核心架构决策（为什么是 ollama 而不是 llama.cpp）

**主线 llama.cpp 在 MUSA 5.2.0 / S4000 上会编译成功但启动即崩**：softmax kernel 申请 >48KB 动态共享内存被 MUSA 驱动拒绝，多轮源码补丁无法根治。因此：

- **默认引擎 = 摩尔线程官方 ollama-musa v0.11.7 预编译包**（121MB，含 musa_v4 runner 全套库，解压即用，已实战验证）。
- llama.cpp 主线编译路径保留为 `ENGINE=llama` 实验通道，**默认不跑**——无卡阶段花 80 分钟编译一个起不来的二进制是纯浪费。
- 网关 `claude_proxy.py` 同时讲 OpenAI 和 Anthropic 两种方言，并把任意客户端 model 名改写为引擎注册名 `qwen4u`（客户端发 "claude-sonnet" 也能命中）。

## 需要向用户收集的信息

1. GPU 服务器 SSH：host、port、user、password（必需）。**实例重置后端口会变，以控制台最新复制为准**。
2. 当前实例是**有卡还是无卡**（决定跑 prepare 还是 serve；拿不准就先跑 prepare，它对两种模式都安全）。
3. 公网暴露方式：平台端口映射（AutoDL/seetacloud 自定义服务，默认）/ 另一台服务器 ssh -R / frp 参数。
4. 可选：`PROXY_KEY`（API 鉴权）、`FRPS_ADDR/FRPS_TOKEN`（frp 模式）。

## 操作流（agent 按此执行）

```bash
# ① 无卡（或任意）模式：上传脚本并全量准备（模型 36GB 为大头，~40 分钟，零编译）
bash scripts/deploy.sh <host> <port> <user> <pass> prepare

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

## 坑清单（全部实战踩过，已固化进脚本）

1. **主线 llama.cpp MUSA 编译过、运行崩**：S4000 驱动拒 >48KB 动态共享内存（softmax），补丁无效——用官方 ollama-musa 预编译包，别烧 GPU 时间编译主线。
2. **实例重置 = 新 SSH 端口 = 旧容器指纹**：用旧端口连到的是被回收的无卡旧容器（`/dev/musa*` 为空、mx-smi 无卡），会被误诊为"GPU 损坏"。serve.sh GPU 检查失败时会打印此警示；`status` 命令回显 `hostname/uptime` 指纹，对不上就先核对控制台端口。
3. **下载完成与否看 tar 完整性，不看字节数**：镜像站返回错误页/416（Range 越界=文件已完整）都会伪装成"卡住"。`delta=0` ≠ 失败；`tar tzf` 通过即完整。fetch_ollama.sh 以此为准并多镜像轮询。
4. **ssh 一行命令里 `pkill -f` 会自杀**：远端 bash -c 的整条命令串就是进程 cmdline，模式自匹配直接杀掉会话。用 `pkill -x <精确进程名>`（如 `pkill -x curl`、`pkill -x ollama`），或确保模式不在命令串字面出现。
5. **沙箱/CI 出网受限**：ssh 走 `SSH_PROXY_CMD`（HTTP CONNECT 助手）；下载一律镜像矩阵（模型 hf-mirror.com，github/ghfast.top 前缀，pip 走 sjtu 源）；模型单文件下载用 Content-Range 定权威大小。
6. **ssh 长任务必须 nohup + 落盘日志 + 轮询 state.json**，部署脚本已这样封装；agent 不要裸跑长命令等 stdout。
7. 平台隧道模式下公网只映射 6006 一个端口 → proxy 已做 OpenAI 直通，**两种 API 都走 6006**；sshr/frp 模式则直转 8082。
8. MUSA 不是 CUDA：mx-smi 代替 nvidia-smi，驱动 5.2.0-server；模型是单文件或双分片 GGUF（单文件优先，双分片 `-m` 指向第一个分片）。
9. **客户端 model 名五花八门**（桌面 Claude 还会拼出 /v1/v1/messages 路径）：网关改写 model → `qwen4u`，路径三变体（/messages、/v1/messages、/v1/v1/messages）全收。

## 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `PROXY_KEY` | 空（不鉴权） | 代理层鉴权，客户端以 `x-api-key` 或 Bearer 携带 |
| `ENGINE` | ollama | ollama（官方预编译）/ llama（实验，MUSA 5.2.0 已知启动崩） |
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
