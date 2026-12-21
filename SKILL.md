---
name: gpu-llm-deploy
description: "One-command deployment of GGUF LLMs on ANY GPU host from just an SSH account: device profiles with community-optimal configs (AMD Strix Halo/Point AI Max, NVIDIA Tesla V100/P40/T4/A10/A100/L4/L40S, Apple M-series Metal, Moore Threads MUSA S4000, CPU-only), pre-flight architecture check BEFORE renting (zero cost), KV-cache budget math for 256k-1M context, device-profile perf ladder (fa/KV-quant/MTP/parallel auto-degrading, never hard-fails), boot autostart, public OpenAI+Claude compatible API, frp/ssh tunnel. Optional absorbed capabilities: local ASR transcription (asr-pro matrix, txt/srt/json + RTF), swarm batch prompting, saturation-point concurrency benchmark (hw-maximizer), split-volume asset hosting, Hiksemi (海康智存) share fetching + 12-pack capability registry (LLM/OCR/TTS/image/video/music/detection). Invoke when user asks to deploy/run any GGUF LLM on a rented GPU box (AMD/NVIDIA/Apple/MUSA), wants per-device optimal configs, boot-auto API service, or asks to squeeze max throughput from their machine."
---

# gpu-llm-deploy · 多平台 GPU LLM 一键部署（v4）

从一份 SSH 账号出发：预检（0 元）→ 设备档案定最优配置 → 无卡准备 → 有卡起服 → 公网双方言 API。默认部署 LLM；ASR 转写、蜂群批处理、并发调优为内化可选能力。

## 何时用

- 任何 GPU/统一内存/CPU 主机上部署 GGUF LLM 成开机自启服务（OpenAI + Claude 双方言）。
- 用户给出设备型号（AI Max+ 395 / V100 / P40 / T4 / A100 / L4 / L40S / M 系列Mac / S4000…），要**该设备社区最优配置**（fa、KV 量化、MTP、并发、ctx 阶梯）。
- 要 256k+ 尽量 1M 上下文：`check_arch.py --kv-budget` 先算显存预算。
- 本地转写音频（asr-pro 能力）、批量 prompt 蜂群（mac-swarm 能力）、找并发饱和点（hw-maximizer 能力）。
- 从海康智存分享链接（cloud.hiksemi.cn/#share-XXXX）拉权重/配置包：hiksemi_fetch 零浏览器直连。

## ⓪ 设备档案系统（v4 核心，单一数据源）

`scripts/manifests/devices.json`（~16 profile）= 每类设备的社区最优配置事实表；`scripts/remote/probe_device.py` 探测本机 → 匹配 profile → 输出配置：

```bash
python3 scripts/remote/probe_device.py           # 人读摘要
python3 scripts/remote/probe_device.py --serve   # bash-sourceable DEV_*（serve.sh 自动调）
python3 scripts/remote/probe_device.py --json    # facts+profile+config 机读
python3 scripts/remote/probe_device.py --asr     # ASR 矩阵一行 JSON
```

| profile | 关键配置（社区实测收敛值） |
| --- | --- |
| strix-halo-128/64（AI Max+ 395, gfx1151） | Nathanw1014 v0.7.5 Vulkan portable；fa on + KV q8_0/q8_0（**必需**，f16 掉速）；parallel 1（QSA 池单槽 bug）；b2048/ub1024；7 个 GGML_VK_* env；MTP n-max 3；BIOS UMA 512MB 靠 GTT；禁 mmap |
| strix-point（890M gfx1150/1152） | 同构外推 gfx1151 配置（notes 标注未实证，首跑 llama-bench 校准） |
| nvidia-v100 / p40 | fa **off**（FA2 无 Volta/Pascal 内核）+ KV f16 only；P40 需 `nvidia-smi -pm 1` |
| nvidia-t4 | fa on、KV q8_0/f16、无 bf16 |
| nvidia-a100 / a10 / ada(L4/L40S) / generic | fa on + KV q8_0/q8_0；ladder 顶档按卡位，失败自动降 |
| apple-m1 | fa **off** 起步（Metal fa 崩溃报告）；KV q8_0；threads=性能核 |
| apple-m-series (M2-M5) | fa on；KV q8_0/q8_0；GPU 上限≈75% RAM（sysctl iogpu.wired_limit_mb 可提）；Ollama≥0.40 MLX 后端最速（需 MLX 格式，GGUF 仍走 llama.cpp） |
| musa-s4000 | stock ollama-musa / master 编译轨；fa on 阶梯起步（>48KB smem 崩溃风险） |
| cpu-generic | pip llama-cpp-python；MoE experts>1.2×RAM 自动盘流 |

profile 未命中 → probe 输出 `profile=NONE`，此时**不要猜**：把社区调研结论加进 devices.json 再跑（新增 profile 照现有字段抄）。

## 操作流（agent 按此执行）

```bash
# ⓪ 租卡前（0 元）：架构预检 + KV 预算 —— 不通过禁止租有卡实例
python3 scripts/remote/check_arch.py --finger <hf-repo-id> [file.gguf]   # exit 3=引擎阶梯
python3 scripts/remote/check_arch.py --kv-budget <free_gb> <hf-repo|file.gguf>  # 256k/1M 可行性

# ① MUSA 有卡实例（AutoDL S4000 等）——完整部署主线
bash scripts/deploy.sh <host> <port> <user> <pass> prepare               # 无卡模式全量准备
bash scripts/deploy.sh <host> <port> <user> <pass> serve                 # 有卡起服（自动阶梯+降档）
bash scripts/deploy.sh <host> <port> <user> <pass> serve sshr <中转…> [rport]   # 或 frp
bash scripts/deploy.sh <host> <port> <user> <pass> status

# ② 任意已登录主机（AMD/NVIDIA/Apple/CPU）：直接起 llama-server
python3 scripts/remote/probe_device.py            # 探测 → ~/.cache/gpu-llm-deploy/device.json
eval "$(python3 scripts/remote/probe_device.py --serve)"
llama-server -m <model.gguf> -c 131072 $DEV_BARGS $DEV_TARGS $DEV_EXTRA \
    -fa $DEV_FA -ctk $DEV_CTK -ctv $DEV_CTV --parallel $DEV_PARALLEL

# ③ 有卡一键调优（实测覆盖档案静态值，重启自动采纳）
bash scripts/bench_tune.sh
```

llama 轨启动阶梯（v4）：probe 预填 `ctx:fa:ctk:ctv:spec` 每档 + 末档恒为安全兜底（fa off/KV f16/无 MTP）；`bench_tune.sh` 实测 `tuned.*` 覆盖档案静态值；任一档失败自动降档，永不硬失败。`LLAMA_CTX_MAX`/`LLAMA_PARALLEL`/`MTP=0` 可调。

## 内化可选能力

```bash
# ASR 本地转写（asr-pro）：探测矩阵选模型/精度/beam，txt/srt/json 三件套 + RTF 实测
bash scripts/install_asr.sh
python3 scripts/remote/asr_transcribe.py <音频或目录...> [--lang zh] [--outdir DIR]
#   zh 自动注入标点 initial_prompt；RTF<1 = 快于实时；无 GPU 是一等路径（CPU int8）

# 蜂群批处理（mac-swarm）：tasks.jsonl → 并发打本地 llama-server，幂等+重试2次
python3 scripts/remote/swarm_batch.py --tasks tasks.jsonl --results results/ [--status]
#   并发默认取设备档案 parallel（--slots 覆盖）；行格式 {"id","prompt","system"?,"out"?,"max_tokens"?}

# 并发饱和点（hw-maximizer）：内置基准或真实命令强扩展，效率<75% 即过饱和
python3 scripts/remote/bench_ladder.py                    # builtin
python3 scripts/remote/bench_ladder.py --cmd "python3 scripts/remote/swarm_batch.py --slots {n} --tasks t.jsonl" --max 8

# 大资产分卷托管（GitHub Release 直链，2G 分卷 + sha256 清单）
bash scripts/pack_assets.sh pack <weights-dir> gguf-q4    # → 分卷 + 清单 + rejoin 命令
bash scripts/pack_assets.sh join gguf-q4.tar.zst dest/    # 校验+合并+解包

# 海康智存分享拉取（hiksemi）：零浏览器协议（msgType=333 md5 签名 → get_list 递归 → Range 续传）
python3 scripts/hiksemi_fetch.py --share A9Y9PZ --pass 5807 --list     # 罗列全树
python3 scripts/hiksemi_fetch.py --share A9Y9PZ --pass 5807 --dest packs/ \
    --pack GLM-OCR --sha256 SHA256SUMS     # --only REGEX / --max-mb N 护栏可选

# packs 直达托管（v4.2）：海康 → GitHub Release 'packs'，零磁盘流水线
#   （流式下载→sha256→tar→zstd 帧→≤1.5G 卷→上传；断点续跑 state.json）
export GH_TOKEN=ghp_xxx   # 需要 repo write
python3 scripts/gh_host.py --pack GLM-OCR --manifest     # 托管整包并注册 gh 字段
python3 scripts/gh_host.py --pack GLM-OCR --dry-run      # 只列计划
python3 scripts/gh_host.py --only 'tokenizer\.json'      # 跨包正则
#   --hf-repo owner/name：源改 HF 仓库（hf-mirror 匿名 API 列文件 + 并行 Range 下载
#   8 workers/8MB 子段；适用于 >100G 超大仓，无需海康分享）
GH_TOKEN=… python3 scripts/gh_host.py --pack Kimi-K3-Uncensored \
    --hf-repo Blackfrost-AI/KIMI-K3-Q2_K-GGUF-ABLITERATED --manifest

# packs 一键配置（v4.2）：任意机器拉取→sha256 校验→合并解包→打印启动命令
bash scripts/pack_setup.sh --list                        # 12 包速查
bash scripts/pack_setup.sh GLM-OCR [dest=./packs/GLM-OCR]
#   llama 包打印 llama-server -m …；视频包打印 sd-cli vid_gen 全参数；
#   权重落盘后按包内 engine/deploy 字段给出具体命令（无需再查文档）

# packs.json 注册 12 包（LLM/OCR/TTS/图像/视频/音乐/鉴伪）：engine+deploy+license 速查
```

## 引擎矩阵（证据见 references/PLAN.md）

| 平台 | 引擎 | qwen4exp/qwen3next | 获取 |
| --- | --- | --- | --- |
| MUSA S4000 | ollama-musa v0.11.7（stock 预编译） | ✗（旧架构 only） | install_runtime.sh |
| MUSA S4000 | llama.cpp master -DGGML_MUSA=1（编译轨） | ✓ 原生 | build_musa.sh，无卡模式编译（CPU 计费） |
| AMD Strix Halo | Nathanw1014/strix-halo-llamacpp v0.7.5 Vulkan portable | ✓ | GitHub releases 直链 |
| CUDA Linux / Apple Silicon | ollama v0.40.22（含 MLX 后端，Apple 最速） | ✓ | install_runtime.sh，免编译 |
| AMD 其他 / CPU | llama.cpp Vulkan wheel / pip llama-cpp-python | ✓ | 官方 releases / pip |

网关 `claude_proxy.py` 双方言 + 模型名改写（客户端发 "claude-sonnet" 也命中）。

## 需要向用户收集的信息

1. 主机 SSH：host/port/user/password（实例重置后端口会变，以控制台为准）。
2. 设备型号（决定走哪个 profile；拿不准就跑 probe_device.py）。
3. 公网暴露：平台端口映射 / ssh -R / frp。
4. 可选：`PROXY_KEY`、`FRPS_ADDR/FRPS_TOKEN`。

## 文件与状态

- 远端根目录 `/root/autodl-tmp/qwen-deploy/`：`scripts/ models/ ollama/ logs/ frps.env state.json`（phase: building→prepared→ready→serving）。
- 本地探测缓存 `~/.cache/gpu-llm-deploy/device.json`（probe/asr/swarm 共享）。
- `scripts/manifests/packs.json`：海康能力包注册表（12 pack：id/category/engine/files/deploy/license/notes）。
- 幂等原则：每步先查产物，已完成即跳过；所有脚本可安全重跑。

## 坑清单（完整 18 条见 references/lessons.md，此处最高频）

1. **架构预检先于租卡**：`--finger` 只拉头 16MB；`--kv-budget` 只需 block_count/head_count_kv/key_length。
2. **KV 量化前提**：fa=on 才能安全 V-quant；V100/P40 无 FA2 → KV 恒 f16；llama.cpp 无 fp8 KV（vLLM 专属），上限 q8_0。
3. **Strix Halo 双坑**：QSA 池 `--parallel 1`（>1 desync）；HIP 轨 qwen4exp KV 必须 f16（q8_0 GGML_ASSERT）。Vulkan 轨无此限。
4. **统一内存不是显存**：Metal 上限≈75% RAM；BIOS 大 carve 是反模式（Strix Halo 靠 GTT）。
5. **ssh 一行 `pkill -f` 自杀**：用 `pkill -x` 或 `[s]` 括号。
6. 下载看 tar 完整性不看字节数；沙箱出网走 `SSH_PROXY_CMD` + 镜像矩阵（hf-mirror/ghfast.top/sjtu pip）。
7. 平台隧道 6006=两 API 同口；sshr/frp 直转 8082。MUSA 判据链 mx-smi→lspci→引擎发现。
8. **MUSA 老版本 llama.cpp 启动即崩**（softmax >48KB smem）：阶梯第二档 fa off 是为此准备的，不是装饰。

## 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `PROXY_KEY` | 空 | 代理层鉴权 |
| `ENGINE` | ollama | ollama / llama（llama.cpp 轨，qwen4exp 用） |
| `OLLAMA_MODEL` | qwen4u | 引擎注册名（网关改写目标） |
| `LLAMA_CTX_MAX` / `LLAMA_PARALLEL` / `MTP` | 档案顶档 / 档案值 / 1 | 阶梯顶档 / 并发槽 / MTP 开关 |
| `LLAMA_API_KEY` | 空 | llama-server 原生鉴权 |
| `TUNNEL_MODE` | platform | platform / sshr / frp |
| `SSH_PROXY_CMD` | - | 沙箱 ssh HTTP CONNECT 助手 |
| `SWARM_ENDPOINT` / `SWARM_MODEL` / `SWARM_SLOTS` | 本地 8081 | swarm_batch 端点覆盖 |
| `ASR_MODEL` | 矩阵决定 | asr_transcribe 模型覆盖 |
| `HF_MIRROR` | AtomicChat GGUF 仓库 | 模型下载基址 |
| `FRPS_ADDR/FRPS_TOKEN/FRPS_PORT/FRPS_RPORT` | - | frp 参数 |

## API 形态（同一公网入口）

```bash
curl <public>/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen","messages":[{"role":"user","content":"hi"}]}'   # model 名任意
curl <public>/v1/messages -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"claude-3-5-sonnet","max_tokens":256,"messages":[{"role":"user","content":"hi"}]}'
curl <public>/health
```
