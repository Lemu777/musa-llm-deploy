# 部署最完美方案（2026-12 定稿，全部结论有源码/二进制/实测证据）

## 一、已确证事实链

| # | 事实 | 证据 |
|---|---|---|
| F1 | 目标模型真身：arch=`qwen4exp`（官方真架构），41 层 / 256 experts / MTP(nextn) / SSM 混合 + lightning indexer + hyper-connections + PLE，ctx 1M | GGUF 头 16MB Range 拉取解析（check_arch.py --finger） |
| F2 | llama.cpp master **原生支持 qwen4exp**（`LLM_ARCH_QWEN4EXP`）及全套 indexer/hyper-connection/PLE KV | llama-arch.cpp:51,352-398 |
| F3 | ollama v0.40.22 官方包 libllama.so 含 `qwen4exp` 字符串 → CUDA/Mac **免编译** | 解包 strings 实测（本沙箱） |
| F4 | ollama-musa（Moores fork）最高 v0.11.7，不含 qwen4exp/qwen3next → MUSA 无现成引擎 | 实机实测 unknown model architecture |
| F5 | llama.cpp 超参 kv 用 u32 是**标准**（模板按 hparams 字段类型推导），此前"非标准打包"判读作废 | llama-model-loader.cpp GKV<T> |
| F6 | 元数据补丁 qwen4exp→qwen3next 是死路：0.11.7 也不认识 qwen3next，且该模型含 indexer/PLE 与 qwen3next 非完全同构 | 实机 + kv 全景 |
| F7 | 主线 llama.cpp 在 MUSA 5.2.0 上编译过、但 llama-server 启动即崩（softmax kernel >48KB dynamic smem 被驱动拒）——**老 master 实测；新 master 未验证** | 实机多轮 |
| F8 | 无卡模式有 CPU + MUSA SDK（PyTorch-musa 镜像自带）→ **编译零 GPU 费**（有卡计费 ~10 倍） | AutoDL 计价 |
| F9 | AutoDL 出网仅放行 22/80/443 等；frps bindPort=443 实测通 | 实机 |
| F10 | GGUF 解析规格（头 `<IIQQ>` 24B、tensor offset 相对数据段）与 ollama manifest 三要点 | lessons.md L3/L17 |

## 二、引擎 × 平台矩阵

| 平台 | 引擎 | qwen4exp | 获取方式 | 备注 |
|---|---|---|---|---|
| MUSA S4000 | **llama.cpp master `-DGGML_MUSA=1`** | ✓ | 无卡模式源码编译 | 唯一现役路线；残留 F7 运行期风险需实机首验 |
| CUDA Linux | **ollama v0.40.22** 官方包 | ✓ 已验证 | 官方 tar.zst 解包即用 | 免编译 |
| macOS | **ollama darwin v0.40.22** | ✓ 同核 Metal | 官方 tgz | 免编译 |
| MUSA 保底 | Moores fork 未来版本 | — | 观察 repo releases | 被动选项 |

## 三、执行剧本（下次租卡照此走）

**第 0 步 · 租卡前（本地/沙箱，0 元）**
```bash
python3 scripts/remote/check_arch.py --finger <hf-repo-id>   # exit 0=现成引擎 / 3=需编译轨
```
判定 exit 3 时先看完本 PLAN 第二节再租卡。**预检不通过，禁止租有卡实例。**

**第 1 步 · 无卡模式（CPU 计费 ~0.1×）**
1. `deploy.sh ... prepare`：模型 36GB（16 路断点续传）+ 脚本 + `frps.env` 落数据盘
2. `scripts/remote/build_musa.sh`：SDK 诊断（找 musa_blk.h / SDK 版本）→ cmake GGML_MUSA → llama-server 落盘；失败打印缺头文件的精确路径和 SDK 版本对照
3. 本地复核：`check_arch.py <gguf>` 应报 ENGINE-LADDER（与 finger 一致）

**第 2 步 · 有卡模式（GPU 计费）**
1. `ENGINE=llama serve.sh`：llama-server 直连 GGUF（L18 免 manifest 体系）→ claude_proxy :8082 → frp(443) → 双方言冒烟 → state=serving
2. 若启动崩（F7）：阶梯降级 ctx（serve.sh 已内置 64K→16K 循环 + `-fa off`）；全部日志落盘 logs/；连续崩溃则保留无卡结论，回报 Moores issue + 等新 fork

**第 3 步 · 常驻**：watchdog 自愈（L8）+ `deploy.sh status` 巡检指纹。

## 四、成本护栏（硬规则）

1. 架构预检（第 0 步）不通过 → 不租有卡。
2. 一切 CPU 可完成的事（下载、编译、补丁、自测）在无卡模式做完。
3. frp 控制端口 443；平台 6006 映射为兜底。
4. 状态以 state.json 为准，冒烟在预热完成后（L15）。

## 五、运行时包 v2（跨平台一键、免编译）

```
runtime/
  install.sh          # 平台探测: mx-smi→MUSA / nvidia-smi→CUDA / Darwin→Metal
  manifests/          # 锁定版本+URL: musa.env cuda.env mac.env
  scripts/            # 全平台共用: claude_proxy.py / import_hardlink.py /
                      #   check_arch.py / patch_arch.py / serve*.sh / tunnel.sh
  bin/                # 可选缓存: ollama-linux-amd64 v0.40.22 (1.7GB, 已验证)
```
CUDA/Mac：`install.sh` 用缓存或按 manifest URL 拉官方包，解包即用（零编译）。
MUSA：`install.sh` 拉源码 + 走 build_musa.sh（无卡编译）；脚本与 CUDA/Mac 完全同一套服务栈。

## 六、故障手册

全 18 条实战教训（含 GGUF 解析规格、manifest 三要点、自杀式 pkill、出网端口、GPU 判据链）见 [lessons.md](lessons.md)。

## 七、性能极致化（v3.1，借鉴 Strata）

勘察结论：[Niko1221/Strata](https://github.com/Niko1221/Strata)（MIT）是 llama.cpp 深度 fork——自研 GGML（无 CUDA 后端）+ 自研 GPU 栈 `src/kernels/{cuda,hip,cpu}`（74 个 .cu）+ mgpu 运行时；官方支持 Qwen4-35B-A3B；**无 MUSA 后端**。借鉴三件落地：

| Strata 技术 | 本仓库落地 | 状态 |
|---|---|---|
| automatic tuning | `bench_tune.sh`：llama-bench 扫 fa×KV×batch → `state.json tuned.*` → serve.sh 自动采纳 | 沙箱桩测通过，真卡数字待采 |
| KV cache 量化 | serve.sh 阶梯默认 `-ctk q8_0`（KV 显存减半≈上下文翻倍），V 量化仅 fa=on 时试 | 逻辑桩测通过 |
| MTP/speculative 默认开 | GGUF 内嵌 NextN 头自动 `--spec-type draft-mtp`（master 端 spec_mtp 直接用目标模型，零额外文件）；`check_arch.py --has-mtp` 预检 | flag 名已对 master arg.cpp/speculative.cpp 核实 |
| fork 本体复用 | `STRATA=1 build_musa.sh` 实验轨：CUDA API 面机械 musify → 编译 → 失败自动回退主线 | **未实测**（沙箱无 MUSA SDK/GPU） |

启动阶梯：`ctx:fa:ctk:ctv:spec` 六档 262144→16384，失败逐档降级；并发 `--parallel ${LLAMA_PARALLEL:-4}`（槽均分总 ctx）。

## 八、设备档案系统（v4）

单一数据源 `scripts/manifests/devices.json`（~16 profile）+ `probe_device.py` 纯函数匹配。勘察来源与关键结论：

- **Strix Halo (AI Max+ 395, gfx1151)**：[Nathanw1014/strix-halo-llamacpp](https://github.com/Nathanw1014/strix-halo-llamacpp) v0.7.5 Vulkan portable（QSA indexer 池缓存修复 pp+49%/tg+16%）；KV q8_0/q8_0 必需（f16 掉到 70t/s）；`--parallel 1`（QSA 池单槽上游 bug，非 qwen4exp 可 4）；7×GGML_VK_* env；MTP n-max 3 (+33% decode)；BIOS UMA 512MB 靠 GTT、禁 mmap；HIP 轨 qwen4exp KV 必须 f16（q8_0 GGML_ASSERT crash）。
- **Strix Point (gfx1150/1152, 890M)**：无直接社区配置，同构外推 gfx1151（档案 notes 标注，首跑 llama-bench 校准）。
- **NVIDIA**：FA2 无 Volta/Pascal 内核 → V100(SM70)/P40(SM61) fa off + KV f16 only；T4(SM75) fa on 无 bf16；A100/A10/Ada(L4/L40S) fa on + KV q8_0/q8_0；llama.cpp KV 上限 q8_0（fp8 是 vLLM 特性）；P40 需 persistence mode。
- **Apple M**：GPU 上限=recommendedMaxWorkingSetSize≈75% RAM（sysctl iogpu.wired_limit_mb 可提）；fa M2+ 稳定 on、M1 off 起步；KV q8_0 推荐；带宽 M1 68→M5 Max ~410 GB/s；Ollama≥0.40 MLX 后端最速（GGUF 轨仍 llama.cpp）。
- **KV 公式**：bytes/tok = 2×n_kv_heads×head_dim×n_layers×bpe（q8_0 bpe=1.125）；qwen3-32B q8_0 131KB/tok → 256k≈33GB、1M≈131GB（仅 ≥96G 预算+小模型可达 1M）；`--kv-budget` 按 55% free 取 2 的幂向下。
- **多槽注意**：`--parallel N` 把 KV 切 N 份，档案 ladder 按单槽预算。

### 内化溯源

| 能力 | 源 | 抽象方式 |
|---|---|---|
| ASR 矩阵 | [Lemu777/asr-pro](https://github.com/Lemu777/asr-pro)（gather/decide 纯函数、决策矩阵、zh prompt、RTF） | `asr_transcribe.py` + probe `decide_asr`（GPU 轨限定 backend=cuda） |
| 蜂群批处理 | mac-swarm-autopilot swarm.py | `swarm_batch.py`，并发=档案 parallel |
| 饱和点/画像 | [Lemu777/hw-maximizer-skill](https://github.com/Lemu777/hw-maximizer-skill)（阶梯加压、效率<75% 判过饱和、瓶颈五分类） | `bench_ladder.py` + probe 画像字段（物理/逻辑核/HT/NUMA/swap/磁盘/jobs） |

## 九、海康能力包注册表（v4.1）

海康智存（cloud.hiksemi.cn）分享协议逆向，零浏览器直拉；注册表 `scripts/manifests/packs.json`（12 pack），fetcher `scripts/hiksemi_fetch.py`。

### 协议（对真分享 A9Y9PZ 全链路实测）

1. **铸 token**：`POST https://api.hikstorage.com/gateway/api`，`{head,body}`；`accessToken = md5("8imei333" + msgId + SECRET)`（SECRET=`DCAB251E121F318EC40CA11C30346DCF`，msgType=333，sourceType=8/sourceId=imei）；body 仅 shareId+linkPassword 必需（deviceSn/localAccount 可空）。缺提取码 → code 509。
2. **列目录**：GET 目录 accessUrl（`action=get_list&path=<设备路径>&mode=3&page=N&pagesize=M`）→ NAS 原生 `{list:[{name,isdir,size}],count,totalpage}`，**无 per-file accessUrl**（pagesize=30 会截断，fetcher 固定 200 + 翻页）。
3. **下载**：同 token 改 `action=download`、`path=<父目录>/<文件名>`，去 mode/page/pagesize → 200；HTTP Range 续传。token 时效宽松（>500s 仍有效）。代理主机从 accessUrl 原样取 base，勿拼。

### 12 pack 一览（细节见 packs.json deploy/notes 字段）

| id | 类 | 要点 |
|---|---|---|
| Qwen4-MoE | llm | **skill 默认模型** 35.9G 单文件 gguf + llama.cpp v1.1.1 锁版构建套件（cuda/musa/cpu 三脚本） |
| Jev-flash | llm | OpenJev-Flash-9B，`-c 16384 -np 2`，单 token 字母决策（max_tokens 4, temp 0）；Q4_K_M 79.3% 适配 8G GPU；CC BY-NC 4.0 |
| Humanizer | llm | humanizer-12b Q4_K_M，走设备档案阶梯 |
| GLM-OCR | ocr | 0.9B，OmniDocBench V1.5 94.62 第一，1.86 页/s，Ollama 可部署 |
| Qwen-TTS | tts | Qwen3-TTS-1.7B，10 语言，97ms 流式首包；apache-2.0 |
| Qwen-image | image | Qwen-Image-2.1-Turbo GGUF 15.3G + mmproj 1.1G（sd.cpp/ComfyUI） |
| Anima | image | 2.9B ComfyUI 原生，Cosmos-Predict2-2B 底模；Turbo CFG1 8-12 步 |
| NoobAI | image | SDXL **v-pred**：EulerDiscrete + v_prediction + rescale_betas_zero_snr；832×1216 28 步 CFG5 |
| MiniMaxH3 | video | sd-cli `--mode vid_gen` 四件套 ~32G 需 20G GPU（TE 走 CPU）；合规红线 |
| WeMM-Video | video | **weights-only 无 configs**（待上游识别，勿部署） |
| ACE-Music | music | configs 多量化（fp8/int4/mlx…），权重不在分享内，代码在 GitHub |
| AIGC-Detect | detection | DetectAnyLLM PEFT adapter zh/en（Qwen2-0.5B 底座） |

## 十、GitHub 直达托管 + 一键配置（v4.2）
- 约束：21G 磁盘托管 118.6G ⇒ 零磁盘流水线（海康流式下载→sha256→单成员 tar→zstd -1 帧→≤1.5G 卷→Release 上传→删卷）；1 帧=1 卷=1 asset，帧序确定 ⇒ 断点续跑=不可变前缀（state.json 每帧落盘）。
- asset 命名：`<Pack>__<rel 拍平>.tar.zst.part-NN` + `.sha256`（pack_assets.sh join 直接兼容）。
- `pack_setup.sh`：token API 优先、expanded_assets HTML 匿名兜底（匿名 API 60/h 会耗尽）；拉卷→sha256sum -c→join→按类别打印启动命令。
- 长跑顺序（小→大）：GLM-OCR → Jev-flash → Humanizer → Qwen-TTS → Anima → NoobAI → WeMM-Video → MiniMaxH3 → Qwen-image → Qwen4-MoE（skill 默认模型压轴）。
- 硬坑：bytearray 切片赋值长度不匹配会缩容（tar header 508≠512 校验和坏）；字节流 gzip/zstd 帧拼接 `cat part-* | zstd -dc` 天然支持。
