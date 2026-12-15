# 实战教训全记录（L1~L18）

每条都是真金白银（GPU 租金 + 数小时排障）换来的，已固化进对应脚本。标 ★ 的直接改变了架构决策。

## 机器与环境

**L1 ★ 实例重置 = 新 SSH 端口 + 全新容器**。用旧端口连上的是被平台回收的旧/新容器，指纹（hostname/uptime）完全不同，一切"GPU 损坏"诊断先核对 `hostname`。→ serve.sh GPU 失败时打印此警示；deploy.sh status 回显指纹。

**L2 ★ `/dev/musa*` 缺失 ≠ 无卡**。MUSA 5.2-server 栈计算路径走 `/dev/mtgpu.N`（misc 设备，major 10），旧镜像才有 `/dev/musa*`。GPU 判据链 = mx-smi/mthreads-gmi → lspci "Moore Threads" → 引擎实测发现。→ serve.sh 证据链检查。教训：不要拿旧机器的判据套新环境。

**L5 ★ 出网封非常用端口**。AutoDL 新机器出网只放行 22/80/443 等常用端口，frps bindPort 7000 → `dial tcp:7000 i/o timeout`，443 秒通。→ tunnel.sh 默认 FRPS_PORT=443 + `/dev/tcp` 出网预检 + baidu 探测分流诊断。

**L13 frps.env 落在数据盘 `$ROOT/frps.env`**（系统盘重置不丢），serve.sh `set -a` source 后再起子进程，否则 tunnel.sh 拿不到 FRPS_ADDR。

**L14 沙箱/CI 出网抖动**：HTTP CONNECT 代理会随机 "Connection closed by UNKNOWN port 65535"，一切远端操作可重试即重试；ssh 走 `SSH_PROXY_CMD`。

## 进程管理

**L4 ★ 自杀式 pkill**。ssh 一行命令里 `pkill -f "serve_ollama"` 会匹配到自身 `bash -c` 的 cmdline，把自己杀掉，后续命令全部不执行且无报错。用 `pkill -x <精确名>` 或 `[s]erve_ollama` 括号技巧。

**L7 ★ pgrep 收养外来引擎**。手动 `ollama serve`（默认 ~/.ollama 目录）满足 `pgrep ollama` 守卫，正确引擎永不启动，/api/tags 永远为空。→ serve_ollama.sh 读 `/proc/<pid>/environ` 校验 OLLAMA_MODELS 归属，不符先杀再启。

**L8 ★ 平台 rsync/克隆洗刷数据**。平台侧磁盘克隆/迁移会把 models/manifests+blobs 清空而源 GGUF 可能保留。→ serve.sh 60s watchdog：tags 无 qwen4u 且源在 → 重建软链 + 重导入（heal.log）。

**L9 导入幂等 + blob 自恢复**。import_hardlink.py：manifest 存在即跳过；GGUF 源丢了就找 >30GB blob 复用。

## ollama 私有格式（零拷贝导入三要点）

**L3 ★ manifest 三要点**（全部静默失败，无报错）：
1. 目录必须是 `manifests/registry.ollama.ai/library/<name>/<tag>`——短名按 registry.ollama.ai 解析，放 registry.localhost 会出现 "tags 可见但 generate 404" 的诡象；
2. config blob `rootfs.diff_ids` 必须是**数组** `["sha256:<gguf_sha>"]`，空字符串被静默拒绝；
3. manifest `config.size` 必须等于 config blob 实际字节数。
→ import_hardlink.py docstring。

**L15 ★ 冒烟要在预热完成后**。36GB 首载要数分钟，立刻 curl 必假阴性。→ 阻塞预热 + 后台 warm-watcher 轮询 /api/ps，loaded=true 才算 ready。

**L18 ★ llama-server 免 manifest 直连**。`llama-server -m xx.gguf` 不经过 ollama manifest 体系，架构支持时优先用它，省掉整个 L3 类坑。 ENGINE=llama 通道保留。

## GGUF 二进制格式（patch_arch.py 三连 bug 的代价）

**L17 ★ GGUF v3 解析规格**：
- 头 24 字节 `<IIQQ>`——version 是 **u32** 不是 u64（写成 `<IQQQ` 读 28 字节，全盘错位）；
- kv 值类型表：0 u8 / 1 i8 / 2 u16 / 3 i16 / 4 u32 / 5 i32 / 6 f32 / **7 bool=1 字节** / 8 string / **9 array**（不是 11）/ 10 u64 / 11 i64 / 12 f64；
- **张量偏移相对数据段**，数据段起点 = 对齐(元数据尾, general.alignment 默认 32)。
→ check_arch.py / patch_arch.py 已按此实现并实战验证（in-place 手术 + .metabak 备份 + 断言 end_meta==对齐点）。

## 引擎与模型代差（核心未解问题）

**L10 ★ 架构门**。ollama-musa v0.11.7（Moores 官方最高版）的 llama.cpp 只认识 qwen2/qwen2moe/qwen3/qwen3moe 等旧架构；**qwen4exp 与 qwen3next 均不认识**——元数据补丁救不了布局代差，`unknown model architecture` 照报。→ check_arch.py 预检器 + ENGINE_ARCHS 矩阵。

**L11 ★ 上游无预编译新引擎**。llama.cpp 官方 v1.1.1 起停发预编译二进制（只有源码）；ollama-musa 停在 v0.11.7。要跑新架构只剩源码编译 MUSA 后端一条路，且此前编译死于 SDK 头文件缺失（musa_blk.h/successor.h），未根治。

**L12 ★ 成本护栏：架构预检必须在租卡之前**。模型架构 × 引擎支持矩阵先查（check_arch.py 只读 GGUF 头，秒级），确认引擎支持再开机烧钱。本次任务 36GB 下载 + 多次重开卡，若先预检可省全部 GPU 费用。

## 部署流程

**L6 `set -a` 传导**：source 的变量默认不导出给子进程，必须 `set -a; . file; set +a`。

**L16 双方言网关已实战验证**：claude_proxy.py 把任意客户端 model 名改写为引擎注册名，OpenAI 与 Anthropic 方言同端口，桌面 Claude 的 /v1/v1/messages 路径三变体全收。

**下载看 tar 完整性不看字节数**（旧坑单）：镜像站错误页/416 伪装成功；`delta=0`≠失败；`tar tzf` 通过即完整。
