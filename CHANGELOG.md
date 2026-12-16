# 更新日志 / Changelog

所有重要改动都会记录在此文件。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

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
