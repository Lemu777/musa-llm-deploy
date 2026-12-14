---
name: musa-llm-deploy
description: "One-command deployment of Qwen4-35B-A3B-Uncensored Q4_K_M on Moore Threads MTT S4000 (MUSA) GPU servers from just an SSH account: cardless-mode prep to save money, boot autostart, public OpenAI+Claude compatible API, frp/ssh reverse tunnel when no public IP. Invoke when user asks to deploy/run Qwen uncensored or any LLM on a rented MUSA/GPU box, wants boot-auto API service, or asks to cut GPU rental cost by preparing in cardless mode."
---

# musa-llm-deploy · MUSA GPU 一键部署 Qwen4-35B-A3B-Uncensored

## 何时用

- 用户提供 SSH（host/port/密码），要把 **qwen4-35b-a3b-uncensored 的 Q4 量化版**部署成**开机自启、公网可调**的服务（OpenAI 与 Claude 两种 API 兼容）。
- 租的是按时计费 GPU 实例（如 AutoDL + MTT S4000），想**先在无卡模式把一切准备好**（下载 38.6GB 模型、装依赖、尝试编译），切有卡后直接起服务，把贵的有卡时间压到最短。
- 机器没有公网 IP：用户会再给一台有公网的服务器做 `ssh -R` 内网穿透，或提供 frp 参数。

## 需要向用户收集的信息

1. GPU 服务器 SSH：host、port、user、password（必需）。
2. 当前实例是**有卡还是无卡**（决定跑 prepare 还是 serve；拿不准就先跑 prepare，它对两种模式都安全）。
3. 公网暴露方式：平台端口映射（AutoDL 自定义服务，默认）/ 另一台服务器 ssh -R / frp 参数。
4. 可选：`PROXY_KEY`（API 鉴权）、`LLAMA_API_KEY`（直达 llama-server 鉴权）。

## 操作流（agent 按此执行）

```bash
# ① 无卡（或任意）模式：上传脚本并全量准备，轮询直到 prepared/building
bash scripts/deploy.sh <host> <port> <user> <pass> prepare

# ② 用户切有卡模式（或重启开机自动触发）后：
bash scripts/deploy.sh <host> <port> <user> <pass> serve            # 平台映射模式
bash scripts/deploy.sh <host> <port> <user> <pass> serve sshr <中转host> <中转port> <中转user> <中转pass> [rport]
#   或 frp（先在远程机 export FRPS_ADDR/FRPS_TOKEN/FRPS_RPORT）
bash scripts/deploy.sh <host> <port> <user> <pass> status           # 随时看状态
```

- prepare 在无卡模式全程 ~80 分钟（38.6GB 模型 16 路下载 ~72min + 低并行编译尝试），**幂等可断点续跑**；编译 OOM 则标记 `building`，留到有卡首启由 serve.sh 用 -j8 补完。
- serve 全链：mx-smi 验卡 → 补编译（若缺）→ llama-server（上下文自动降级 64k→48k→32k→16k 实测 OOM 回退，KV f16，-ngl 999，--parallel 4）→ claude_proxy（OpenAI 直通 + Claude 翻译，平台模式单端口 6006 同时暴露两种 API）→ 隧道 → 双 API 冒烟 → `state=serving`。
- **开机自启双保险**：`@reboot` cron + 提醒用户在平台控制台把开机脚本设为 `bash /root/autodl-tmp/qwen-deploy/onboot.sh`（cron 在部分容器里不生效，平台脚本才是保底）。

## 文件与状态

- 远端根目录 `/root/autodl-tmp/qwen-deploy/`：`scripts/`（上传的脚本）、`models/`（双分片 GGUF）、`llama.cpp/`、`logs/`、`state.json`（phase: building→prepared→ready→serving + 各子状态）。
- 幂等原则：每步先查产物（文件大小/二进制存在/pgrep），已完成即跳过；任何脚本可安全重跑。

## 坑清单（已固化进脚本，agent 排障时对照）

1. **无卡 = 0.5 核 + cgroup memory.max 2GB 硬顶**：编译 -j2 且开 2G swap 仍可能 OOM——这是预期路径，不是失败；`building` 状态等有卡补完即可。
2. **GFW 镜像矩阵**：模型走 hf-mirror.com（16 路分块断点续传，单连 ~9MB/s）；pip 走 sjtu 源；github clone 前 `source /etc/network_turbo`（AutoDL 学术加速）；frpc 走 ghfast 镜像。
3. **ssh 长任务必须 nohup + 落盘日志 + 轮询 state.json**，部署脚本已这样封装；agent 不要裸跑长命令等 stdout。
4. **杀进程用 `pkill -f` 锚定完整命令名**（llama-server / claude_proxy.py / frpc），防止误伤。
5. 平台隧道模式下公网只映射 6006 一个端口 → proxy 已做 OpenAI 直通，**两种 API 都走 6006**；sshr/frp 模式则直转 8082。
6. MUSA 不是 CUDA：必须 `GGML_MUSA=1` 编译官方 llama.cpp（MTT S4000 在支持列表），mx-smi 代替 nvidia-smi，驱动 5.2.0-server。
7. 模型是双分片 GGUF（00001-of-00002 + 00002），llama-server 只需 `-m` 指向第一个分片。

## 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `PROXY_KEY` | 空（不鉴权） | 代理层鉴权，客户端以 `x-api-key` 或 Bearer 携带 |
| `LLAMA_API_KEY` | 空 | llama-server 原生 `--api-key` |
| `TUNNEL_MODE` | platform | platform / sshr / frp |
| `PREP_JOBS` / `DL_PARTS` | 2 / 16 | 无卡编译并行度 / 下载分块数 |
| `HF_MIRROR` | AtomicChat GGUF 仓库 | 模型下载基址（Q4_K_M 双分片） |
| `FRPS_ADDR/FRPS_TOKEN/FRPS_PORT/FRPS_RPORT` | - | frp 服务端参数 |

## API 形态（同一公网入口）

```bash
curl <public>/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen","messages":[{"role":"user","content":"hi"}]}'
curl <public>/v1/messages -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"qwen","max_tokens":256,"messages":[{"role":"user","content":"hi"}]}'
curl <public>/health
```

Claude 翻译层（`scripts/remote/claude_proxy.py`）支持流式 SSE 双向转换与 `/v1/messages/count_tokens`，转换函数为纯函数，`tests/test_claude_proxy.py` 11 用例覆盖。
