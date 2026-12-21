# 更新日志 / Changelog

所有重要改动都会记录在此文件。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [v4.2.1] - 2026-12-21

超大 HF 仓库零磁盘托管（Kimi-K3-Uncensored Q2_K，1009.5GB / 38 shards）。

### 新增 Added
- **`gh_host.py --hf-repo owner/name`**：源从海康改为 Hugging Face——匿名走 hf-mirror API（`?blobs=true` 取每文件字节数）列文件，`resolve` URL 用 HTTP Range 拉取；与海康源共用同一条零磁盘流水线（sha256 → tar → zstd 帧 → ≤1.5G 卷 → Release `packs`），packs.json 自动写 `hf:{repo,revision}`。
- **并行分段下载**：单条 hf-mirror 连接 0.1-2MB/s 且易断；改为 curl 子进程 8 workers × 8MB 子段、有界 in-flight 窗口、每子段重试 4 次，速度升至 5-15MB/s（3-4x）。大文件直接流式进 tar，无整文件落盘。
- **确定性 tar**：ustar header 的 mtime 统一写 0，同一源重跑产生完全一致的字节流（续跑/重传可校验）。
- **`packs.json` 新增 `Kimi-K3-Uncensored`**：38 个分片 649 卷 + sha256 清单，托管至 Release `packs`（prefix `Kimi-K3-Uncensored__`）。

### 验证 Verified
- `tests/test_gh_host.py` 7 passed；GLM-OCR 小文件全链路回归通过（201 → 幂等 422/skip → 匿名拉取校验合并）。
- 真长跑：Kimi 50 文件 / 649 卷，帧级 checkpoint 续跑实测（杀进程重启后从已完成卷继续，无重复资产）。

## [v4.2.0] - 2026-12-16

海康 118.6GB 能力包 → GitHub Release 直达托管 + 任意机器一键配置。

### 新增 Added
- **`scripts/gh_host.py`**：零磁盘流式托管。单文件流水线 = 海康流式下载（Range 续传）→ sha256 → 单成员 ustar 流 → zstd -1 帧（1 帧=1 卷=1 asset，≤1.5G < 2G 上限）→ GitHub Release `packs` 上传 → 删卷。asset 名 `<Pack>__<rel 拍平>.tar.zst.part-NN` + `.sha256` 清单（pack_assets.sh join 直接兼容）。断点续跑：`/workspace/.wip/gh-host/state.json` 每帧落盘，帧序确定 ⇒ 已传卷为不可变前缀，重启跳过；URL 过期自动 re-walk 刷新重试 4 次；`--pack/--only/--dry-run/--manifest`（托管完自动在 packs.json 注册 `gh:{tag,prefix}`）。磁盘占用恒 ≤1 卷（21G 小机托管 118.6G 的关键）。
- **`scripts/pack_setup.sh`**：任意机器一键配置。`--list` 12 包速查；`pack_setup.sh <id> [dest]` 资产解析（GH_TOKEN API 优先 / expanded_assets HTML 匿名兜底，不占 API 配额）→ 全卷下载 → sha256sum -c → pack_assets join 解包 → 按 packs.json 类别打印启动命令（llama-server / vLLM / sd-cli vid_gen 全参数 / ComfyUI 落位）。
- **`scripts/gh_tar.py`**：tar 流数学（ustar header / 帧边界 / 续跑偏移换算），纯函数可测。
- **测试**：`tests/test_gh_host.py` 10 例（拍平往返、tarfile 读回 header、帧数学、emit_tail 续跑等价、全管线 rejoin 字节级一致 ×4 尺寸、崩溃续跑、state 往返）；全套 **55 passed**。

### 验证 Verified
- 真链路实测：GLM-OCR configs.zip 1.1MB 上传 201 → 幂等复跑 skip → pack_setup.sh 匿名拉取+校验+合并解包，zip 字节原样（1160795B），exit 0。
- 硬坑实测：bytearray 切片赋值长度不匹配会缩容（uname/gname 6 字节写 8 字节槽 → header 508≠512）——tar 校验和即坏；测试已覆盖 header 读回。
- 后台全量长跑启动（10 包 ~118.6GB，帧级检查点，每包完成 commit+push packs.json）。


内化海康智存（Hiksemi）能力包分发：零浏览器协议逆向 + 12-pack 注册表。

### 新增 Added
- **`scripts/hiksemi_fetch.py`**：海康智存分享直拉（无需浏览器/APP）。协议对真分享 A9Y9PZ 全链路实测：铸 token（gateway `msgType=333`，`accessToken=md5("8imei333"+msgId+SECRET)`，body 仅 shareId+linkPassword 必需）→ NAS 原生 `get_list` 递归列目录（pagesize 200 + 翻页）→ 下载=同 token 改 `action=download`（去 mode/page/pagesize），HTTP Range 断点续传（curl -C - 等价）。`--list` 罗列、`--only` 正则、`--pack` 按 packs.json 选包、`--max-mb` 大文件护栏、`--sha256` 事后校验（流式哈希，不吃满内存）。
- **`scripts/manifests/packs.json`**：share-A9Y9PZ 12 能力包结构化注册表（Qwen4-MoE 35.9G skill 默认模型 + llama.cpp v1.1.1 锁版构建套件 / Jev-9B 决策模型 / Humanizer-12B / GLM-OCR 0.9B / Qwen3-TTS 1.7B / Qwen-Image GGUF / Anima ComfyUI / NoobAI SDXL v-pred / MiniMaxH3 sd-cli vid_gen / WeMM weights-only 待识别 / ACE-Music configs / DetectAnyLLM 鉴伪 adapter），含 engine/deploy/license/notes。
- **测试**：`tests/test_hiksemi_fetch.py` 11 例（签名公式已知样本断言、download/list URL 拼装对真实工作 URL 黄金断言、gateway/NAS 双形态 list 解析、sha256 校验、walk 翻页+URL 装配（网络 monkeypatch）、packs.json 结构不变量）；全套 **45 passed**。

### 验证 Verified
- 真分享 A9Y9PZ 实测：`--list` 全树 29 文件 118.6GB（含嵌套 speech_tokenizer/ 递归）；下载 `MiniMaxH3/SHA256SUMS` 1021B 精确命中；tokenizer.json 链路此前已验 6.8MB 有效。
- `bash -n` 全绿。

## [v4.0.0] - 2026-12-16

更名 **gpu-llm-deploy**：从 MUSA 专用技能泛化为**多平台设备档案驱动**的一键部署，并内化三个已验证技能的能力（asr-pro / mac-swarm-autopilot / hw-maximizer-skill）。

### 新增 Added
- **设备档案系统**（`scripts/manifests/devices.json`，~16 profile 单一数据源 + `probe_device.py` 纯函数匹配）：AMD Strix Halo 128G/64G（Nathanw1014 v0.7.5 Vulkan portable 全套：fa on + KV q8_0/q8_0 + parallel 1 QSA 池 + b2048/ub1024 + 7×GGML_VK_* env + MTP n-max 3 + BIOS/GTT/禁 mmap 注记）、Strix Point（gfx1150/1152 外推标注）、NVIDIA 全梯（V100/P40 fa off+KV f16、T4 q8_0/f16、A100/A10/Ada q8_0/q8_0、generic 兜底）、Apple M1（fa off 起步）/M2-M5（fa on + KV q8_0 + iogpu.wired_limit_mb 注记）、MUSA S4000、CPU 兜底。
- **probe_device.py**：平台探测（mx-smi/nvidia-smi/Darwin/lspci+rocminfo gfx）→ profile 匹配 → `--serve`（bash-sourceable DEV_*）→ `--json` → `--asr`；吸收 hw-maximizer 硬件画像（物理/逻辑核、HT、NUMA、swap、磁盘、cpu/io/mem jobs 建议）。facts+config 落 `~/.cache/gpu-llm-deploy/device.json`。
- **check_arch.py `--kv-budget`**：KV bytes/tok 公式（2×n_kv×head_dim×layers×bpe，q8_0=1.125B/elem）→ 预算 55% free → 向下取 2 的幂推荐 ctx；256k/1M 可行性先于租卡判定。
- **serve.sh llama 轨档案化**：probe 预填每档 `ctx:fa:ctk:ctv:spec` + 末档恒安全兜底；`bench_tune` 实测 `tuned.*` 覆盖档案静态值；`-fa` 改传 on/off（修 v3.1 传 1/0 的隐患）；DEV_TARGS/DEV_EXTRA 注入。
- **内化 asr-pro**：`asr_transcribe.py`（矩阵选型 GPU≥20G large-v3 fp16 beam5 → … → CPU base；ctranslate2 仅 CUDA，Metal/HIP 统一内存回落 CPU 轨；VAD 恒 on；zh 注入标点 prompt；txt/srt/json + RTF 实测）+ `install_asr.sh`（pip cuDNN9/cuBLAS12 + LD_LIBRARY_PATH 入 bashrc）。
- **内化 mac-swarm-autopilot**：`swarm_batch.py`（tasks.jsonl → 并发打本地 llama-server，幂等跳过 + 失败重试 2 + results.jsonl；并发默认取设备档案 parallel）。
- **内化 hw-maximizer-skill**：`bench_ladder.py`（内置基准校准 + `--cmd {n}` 真实负载强扩展；效率 <75% 判过饱和 → `saturation_jobs`）；probe 画像字段。
- **`pack_assets.sh` 分卷托管**：2G 分卷 split + sha256 清单 + join 校验合并解包（权重/运行时/编译产物走 GitHub Release 直链）。
- **测试**：`tests/test_probe_device.py` 18 例（16 平台匹配 / ASR 矩阵 / ladder 安全兜底档 / serve_lines bash 安全 / KV 预算数学 / 档案结构不变量）；全套 **34 passed**。

### 变更 Changed
- SKILL.md `name: gpu-llm-deploy`，全文重写（设备档案系统为第 ⓪ 节）；README 同步更名与 v4 章节。

## [v3.1.0] - 2026-12-16

性能极致化（借鉴 [Strata](https://github.com/Niko1221/Strata)，MIT）：**上下文与并发拉满 + 原生 MTP 自投机**。

### 新增 Added
- **bench_tune.sh 自动调优**（借鉴 Strata automatic tuning）：有卡模式用 llama-bench 扫 `fa × KV量化 × batch` 矩阵，tg 优先/pp 次优自动选优，写入 `state.json tuned.*`；serve.sh 下次启动自动采纳。
- **KV 量化阶梯**（借鉴 Strata KV-quant）：默认 `-ctk q8_0`（KV 显存减半 ≈ 同显存翻倍上下文，1M-ctx 模型收益最大）；V 量化仅在 fa=on 尝试。
- **原生 MTP 自投机**：GGUF 内嵌 NextN 头（`blk.*.nextn.*`）时自动加 `--spec-type draft-mtp`（用模型自身 draft 头，无需单独 draft 模型）；`check_arch.py --has-mtp` 预检（exit 0/4）。
- **启动阶梯重构**：`262144→131072→65536→32768→16384` 六档，每档 `(ctx, fa, ctk, ctv, spec)` 失败降一档，永不硬失败；`LLAMA_CTX_MAX` / `LLAMA_PARALLEL`（默认 4 路并发）/ `MTP=0` 可调。
- **build_musa.sh `STRATA=1` 实验分支**：clone Strata fork → CUDA API 面机械 musify → 尝试编译；任何失败自动回退主线 llama.cpp 轨，日志落盘（沙箱无 MUSA SDK/GPU，**未实测**）。

### 验证 Verified
- `pytest tests/` **18 passed**（新增 --has-mtp 合成 GGUF 三例 + tune_pick 多段 CSV 选优两例）；`bash -n` / `py_compile` 全绿。
- 真卡 perf 数字待上机跑 `bench_tune.sh` 采集（沙箱无法实测 MUSA 推理）。

## [v3.0.0] - 2026-12-16

稳定性与靠谱性强化版：**下载完整性成为硬门禁**，全部运行时组件托管到本 Release——离线机器 / 镜像全挂时依然可装。

### 新增 Added
- **三级源下载 + sha256 硬校验**（`install_runtime.sh`）：每个组件按 本地缓存 → 本仓库 Release 镜像 → 官方上游 → ghfast.top 兜底 依次尝试，任何一源 sha256 不符即弃用换下一源；**校验最终产物而非中间载体**（如 frpc：上游 tar.gz 解出裸二进制后再验 hash）。
- **运行时全托管**（本 Release 附件，`scripts/manifests/*.env` 已指向）：
  - `ollama-v0.40.22-linux-amd64.tar.zst`（CUDA，1.68GB，免编译）
  - `ollama-v0.40.22-darwin.tgz`（macOS Metal，免编译）
  - `ollama-musa-v0.11.7.tgz`（MUSA stock 引擎，121MB）
  - `frpc-0.61.1`（裸二进制，frp 隧道客户端）
  - `musa-llm-deploy-v3.0.0.zip`（源码包）
- 沙箱内逐组件下载 + sha256 实测核对（`runtime-sha256.txt` 四件全验）。

### 修复 Fixed
- **三平台包结构差异导致的解压错层**：ollama-musa tgz 与 linux tar.zst 顶层为 `bin/`+`lib/`（无 `ollama/` 前缀）、darwin tgz 为裸文件——一律取消 `--strip-components`，此前会把 `lib/ollama/libggml-*.so` 解到错误层级（"Not a directory"）。
- `install_runtime.sh` frpc 段整体重写：上游给的是 tar.gz 而校验目标却是裸二进制 hash，三源全数失败 → 改为"解出最终产物再验"。
- `install_runtime.sh` 两处 bash 陷阱：`local` 同行引用未定义兄弟变量（unbound variable）；函数内 echo 日志污染 `$(...)` 返回值（日志改走 stderr）。
- `deploy.sh`：未引号括号导致的语法炸点 `echo "(poll with: ...)"`。
- SKILL.md / 安装器提示中的远程脚本路径错误（实际平铺为 `$ROOT/scripts/build_musa.sh`）。

### 验证 Verified
- `pytest tests/` 13 passed；MUSA 轨冒烟（桩 mx-smi + 真包缓存）两轮通过：引擎解压、frpc 解包+sha、LAYOUT 自检、`frpc -v`=0.61.1 全绿。

## [v2.0.0] - 2026-12-16

基于 MTT S4000 / MUSA 5.2.0 真机多轮实战的全面修复版（18 条实战教训全部固化进脚本）。

### 新增 Added
- **租卡前架构预检** `scripts/remote/check_arch.py --finger <hf-repo>`：HTTP Range 只拉 GGUF 头 16MB，秒判模型架构 × 引擎兼容矩阵（exit 0 = 现成引擎可跑 / exit 3 = 需引擎阶梯）。**预检不通过禁止租有卡实例**——省掉全部 GPU 租金。
- **跨平台一键运行时包** `scripts/install_runtime.sh` + `scripts/manifests/{cuda,mac,musa}.env`：自动探测平台（MUSA/CUDA/macOS），装对应预编译引擎。CUDA/macOS 零编译（ollama v0.40.22 官方包，libllama.so 已验证含 qwen4exp）。
- **无卡编译轨** `scripts/remote/build_musa.sh`：llama.cpp master + MUSA 后端源码编译，含 SDK 头文件诊断（musa_blk.h 等）。编译不需要 GPU——无卡模式 CPU 计费约 1/10。
- `references/PLAN.md`：最完美部署方案（事实链 / 引擎矩阵 / 执行剧本 / 成本护栏）。
- `references/lessons.md`：L1–L18 实战教训全记录。
- `deploy.sh run` 子命令：无卡阶段远程跑任意脚本。

### 修复 Fixed
- **qwen4exp 引擎阶梯**（核心）：llama.cpp master 原生支持 `LLM_ARCH_QWEN4EXP`；ollama-musa v0.11.7（Moores fork 最高版）不认识。元数据补丁到 qwen3next 是死路（已废弃该路线）。
- `serve_ollama.sh`：pgrep 守卫会"收养"外来引擎（OLLAMA_MODELS 目录不对）导致 /api/tags 永远为空 → 改为 `/proc/<pid>/environ` 校验归属，不符先杀再启。
- `tunnel.sh`：AutoDL 出网封非常用端口，frps 控制端口默认改 **443**（7000 会 i/o timeout）；新增出网 `/dev/tcp` 预检与诊断分流。
- `serve.sh`：GPU 判据改为证据链（mx-smi → mthreads-gmi → lspci Moore Threads）——MUSA 5.2-server 栈无 `/dev/musa*`，缺失 ≠ 无卡（计算走 `/dev/mtgpu.N`）；实例重置会换 SSH 端口，失败时提示核对指纹。
- `serve.sh`：`frps.env` 用 `set -a` source，修复隧道变量不传导给子进程。
- `serve.sh`：60s watchdog 自愈——平台磁盘克隆/rsync 洗掉 ollama manifests+blobs 后自动重建软链+重导入。
- `import_hardlink.py`（零拷贝导入）manifest 三要点修复：目录必须是 `registry.ollama.ai`（registry.localhost 会 tags 可见但 generate 404）；config `diff_ids` 必须是数组（空串被静默拒绝）；`config.size` 必须精确。
- GGUF 解析规格修正：头 24 字节 `<IIQQ>`（version 是 u32）、kv 类型表（array=9、bool=1 字节）、张量偏移相对数据段。

### 变更 Changed
- `ENGINE=llama` 语义升级：从"已知启动崩溃的实验通道"升级为 qwen4exp 的正式编译轨（老 master 的 softmax >48KB smem 崩溃在新 master 未复现，待实机首验；serve.sh 内置 ctx 阶梯降级）。

### 已确证事实（详见 PLAN.md）
- u32 超参 kv 是 llama.cpp 标准（模板按 hparams 字段推导）——此前"非标准打包"判读作废。

## [v1.0.0] - 2026-12-15

初版：AutoDL/seetacloud MTT S4000 一键部署（无卡预备、开机自启、OpenAI+Claude 双方言网关、frp/ssh 隧道），默认引擎 ollama-musa v0.11.7 官方预编译。
