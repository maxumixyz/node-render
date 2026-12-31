# Node Render 0.4.4 验证记录

本文记录公开发布前的实机测试。公开版更新了作者署名与文档。原始测试记录里的安装包校验值对应当时的测试包，公开下载文件请对照 Release 附带的 SHA256SUMS.txt。

本轮实测日期为 2026 年 12 月 6 日（温哥华）。

## 安装

安装小包 `node_render-0.4.4.zip`。在 Blender 偏好设置选择 **Install from Disk**，启用 Node Render 和官方 Flamenco 插件。在渲染属性打开 **Node Render → Advanced → Install Manager Component**，选 Manager 所在目录，然后刷新电脑列表。完整操作见 [安装与升级](UPGRADE_0.4.4.zh-CN.md)。

## 回归基线和实现选择

核对了交接清单中的 240 个 SHA-256、14 个内层 ZIP、独立 JS、两个直接解包的对照目录。四个完整 Release 中的安装 ZIP 均与单独提供的安装 ZIP 逐字节相同，安装包中的 Python、JS、manifest 均与相应 Release 源码一致。读取了 53 份日志，共 67,747 行，并检查历史测试记录、状态 JSON、早期输出、101 张截图的缩略图索引。一次 Worker 完成只证明该任务完成。同一个任务的不同日志、截断日志及历史自动测试分别计数。

| 版本 | 在本次审查中的用途 |
|---|---|
| Single Image Render 两版、Adaptive V1、Node Sample V2 | 从空间分块演进到互补采样，明确两类算法的输出差异 |
| 0.3.0、0.3.1 | 采用 0.3.1 的 Windows 实机行为作回归基准。保留映射盘和 UNC 启动、原生整机设备偏好、连续采样区间。53 份记录里有 20 份 0.3.1 Worker 日志以 completed 结束。旧 Barbershop 的部分光照 Pass 曾被手动关闭 |
| 0.4.0、0.4.1 | 外部资源预检会阻断无关贴图。其后真实输入的辅助光照通道出现 NaN，原始素材及完整 EXR 能分别验证这两个问题 |
| 0.4.2 | 一次有效的原场景出图和一次直接写共享 EXR 失败。保留按最终输出选择依赖通道的合并方式 |
| 0.4.3 | 使用本地 spool 和内容校验，失败记录缺少具体系统调用。复现并定位后保留本地暂存、按哈希复用和提交顺序，只替换已定位有问题的大块传输并修复本轮新发现的 Windows 路径问题 |

## 现场故障复现

两台普通账户的 Worker 均通过了 503 字节小文件测试。笔记本上找到了原失败任务的 **165,237,682 字节**本地 EXR。在新的共享目录中调用原封不动的 0.4.3 发布函数，第一次 4 MiB `writer.write(block)` 就抛出 `OSError(22, 'Invalid argument')`，已写计数为零，Python 未返回 winerror。台式机在同一共享上写入 160 MiB 测试文件成功。因此小文件通畅或主机本机成功都不足以验证远端写入。

笔记本使用同一源文件、同一共享、同一用户，64 KiB 和 1 MiB 写入分别通过，包含 flush、fsync、临时文件 SHA-256 读回、锁、重命名及最终哈希复核。全流程分别约 5.03 和 3.44 秒。发布版使用 64 KiB 的无缓冲文件写入。每次写入检查长度。校验失败不会提交任务贡献。最终异常保留原始异常链、操作、错误码、路径，以及复制阶段已完成的字节数。未确认导致 SMB 客户端拒绝 4 MiB 写入的驱动或协议参数。

另外在 Windows 实测中，旧实现混用了 8.3 短路径和长路径，动画结果的相对路径校验报错。较长的共享临时文件名也会在 Blender 的 Python 进程中创建失败。本版统一动画路径基准，并对长文件传输使用 Windows 扩展路径。独立的映射盘和 UNC 往返测试均传输了 503 和 167,772,167 字节，重复发布命中哈希缓存。

## 画面、快照与学习

- 在共享存储找到 0.4.1 失败任务原有的四份 EXR。区间为 `[0,50)、[50,100)、[100,569)、[569,800)`，每份 2048 × 858、44 通道，逐文件核对原回执 SHA-256。独立 OpenEXR 解码器检出笔记本正式贡献中 DiffDir、DiffInd、GlossDir、GlossInd 的 12 个 RGB 分量各 7 个非有限值，四份 Combined 均有限。
- 新运行时用这四份文件生成线性 EXR 和 PNG。以 float64 对每个输入 Combined 像素按样本数加权，再与合并结果对照，最大绝对误差 0.0000024844，RMS 约 0.00000000706。合成器引用的必要通道、Combined、去噪输入或用户请求的多层 EXR 有坏值时，测试验证其拒绝提交。保留了用户启用的渲染 Pass。
- 核对实际原工程与提交快照，6 个外部文件的解析路径一致，且在两份工程中均缺失。现场 PNG 的参照是相同素材状态的原生渲染。无法据此判断作者持有全部原始贴图时的画面。
- 用历史任务登记时实际可用的 0.4.1、0.4.2 计时记录回放本版分配器，两次均直接命中历史，逐样本重现原分配 589∶211 和 576∶224。重置测试使用独立工程标识与测试历史。验证中没有重置生产历史。
- 动画默认按完整帧持续领取，短动画也遵循该设置。**Share Each Frame** 才启用逐帧样本协作。就绪与测速轮询遇到相同状态时省去重复写盘。报告增加测速后的等待时间和预计正式采样阶段耗时。

## 本机和安装包回归

| 检查 | 本次执行结果 |
|---|---|
| 全新安装、覆盖升级 | Blender 4.4.3 的独立配置和扩展仓库中，从磁盘安装、启用、禁用再启用、从 0.4.3 覆盖升级、重启后设置持久化通过。安装测试使用真实官方 Flamenco 插件与临时 Manager HTTP 测试服务 |
| 安装包单元测试与 Manager JS | 183 个 Python 用例，182 通过，1 个 Linux mountinfo 专用用例按平台跳过。15 组 JS 编译器用例通过 |
| 原生输出对照 | 13 个原生输出用例，含 PNG16、JPEG、半浮点 PIZ、多视图、裁剪、合成器 File Output 和保存重试。像素或解码样本逐项比对 |
| 合并与恢复 | 20 个输出依赖及坏值测试，7 个本地保存与发布故障测试。另测原 Worker 崩溃后换节点继续，仅重算尚未提交的区间。128 样本完整，原生产者归属保留，PNG 与参考图一致 |
| 场景矩阵 | 同一 Blender CPU 构建的 33 项结果，涵盖光照通道、材质、透明、景深、相机、多个视图层、AOV、降噪与回退，以及冷启动、历史命中、迟到节点和配置变化。9 个光照通道重建对照通过 |

## 复核命令

从源码根目录运行。实机分配表和环境边界见本记录后半部分。测试依赖为 `tests/integration/requirements.txt`，仅开发测试需要。

```text
python tools/build_release.py --blender <blender.exe> --output dist
python tests/integration/package_tests.py --addon-zip <install-zip>
python tests/integration/installation.py --blender <blender.exe> --addon-zip <install-zip> --official-addon <flamenco目录> --expected-source addon/node_render --output <安装记录.json>
python tests/integration/installation.py --blender <blender.exe> --addon-zip <install-zip> --previous-zip <0.4.3安装包> --official-addon <flamenco目录> --expected-source addon/node_render --output <升级记录.json>
python tools/probe_storage.py <已存在的绝对共享目录> --mib 160
python tests/integration/local_io.py --blender <blender.exe> --runtime <从安装包解出的runtime> --output <本次本地测试目录>
python tests/integration/native_outputs.py --blender <blender.exe> --runtime <从安装包解出的runtime> --output <本次原生测试目录>
python tests/integration/merge_output_contract.py --blender <blender.exe> --runtime <从安装包解出的runtime> --output <本次合并测试目录>
python tests/integration/run.py --blender <blender.exe> --runtime <从安装包解出的runtime> --work-dir <本次矩阵目录>
python tests/integration/reliability.py --blender <blender.exe> --runtime <从安装包解出的runtime> --work-dir <同一矩阵目录>
python tests/integration/replay_field.py --blender <blender.exe> --blend <对应的工程快照> --runtime <从安装包解出的runtime> --job-root <历史任务目录> --output <新的空目录名>
python tests/integration/field_readback.py <已完成的协作任务目录> --frame 1 --reference <同设置的原生PNG或JPEG>
```

## Windows 双机实测

两台 Worker 都运行 Windows 11 x64，系统构建 26300，Blender 4.4.3 构建 `802179c51ccc`，Flamenco Manager 3.9.3。以下 Barbershop 对照均使用同一份现场工程快照，单帧 2048 × 858、800 样本、PNG、完整原有 Pass 设置。两台机器都保留了各自已保存的 GPU 与 CPU 勾选。Worker 报告列出启用设备，Cycles 的 Path tracing 日志另外确认了 RTX 3070 Ti Laptop 的 OptiX 和 Arc A750 的 oneAPI。勾选状态没有用来推算每块设备的贡献。

| Barbershop 模式 | 样本分配，笔记本 / 台式机 | 提交到完成 | 首任务启动到完成 | 笔记本 / 台式机主采样 | 合并与发布 |
|---|---:|---:|---:|---:|---:|
| 笔记本单机原生 | 800 / 0 | 141.68 秒 | 138.22 秒 | 原生 render 调用 129.55 秒 | 整帧 |
| 双机固定平分对照 | 400 / 400 | 229.40 秒 | 212.99 秒 | 65.41 / 172.54 秒 | 10.34 秒 |
| 双机 AUTO 首次（候选版） | 503 / 297 | 208.73 秒 | 204.73 秒 | 78.92 / 135.30 秒 | 19.05 秒 |
| 双机 AUTO 命中历史 | 594 / 206 | 149.37 秒 | 147.77 秒 | 90.23 / 98.90 秒 | 16.03 秒 |
| 再次 Reset 后 AUTO | 502 / 298 | 188.31 秒 | 185.16 秒 | 80.04 / 127.30 秒 | 19.17 秒 |

首次 204.73 秒使用缺少长路径修复的候选运行时。再次 Reset 的 185.16 秒以及历史、平分、两台单机都使用与最终 ZIP 逐文件相同的运行时。整体时间取自 Manager 的同一时钟。首任务激活日志只精确到秒。每行一次作业，采样两列来自各 Worker 的 Cycles EXR 元数据，包含已贡献的测速样本。两台机器并行，列值不能相加得出总耗时。固定平分使用隔离测试历史注入相同速率，仅用于产生严格的 400 / 400 对照。未改生产历史或增加用户必填参数。

历史命中时，笔记本领取 `[0,594)`，台式机领取 `[594,800)`，没有额外测速。用当时的四条观测及设备快照回放 Blender 面板，预览为 74% / 26%。分配器预测正式阶段各 107.75 / 107.33 秒。两节点的 EXR 同步时间为 6.35 / 7.13 秒，保存、验证、传输合计 10.95 / 5.38 秒。Manager 记录两份采样任务相差约 2 秒完成。按首任务激活到作业完成计，历史分配比平分快 65.22 秒，比笔记本单机慢 9.55 秒。此场景最快的已完成方案是笔记本单机。

对上述每次协作输出，重新读取最终图和各份 EXR、核验哈希，并逐段检查样本总数及边界。历史分配 PNG 与同设置的笔记本原生 PNG 在 RGBA 8 位码值上的 RMS 为 0.458，99 百分位为 2，最大为 47，约 0.40% 的分量差值超过 2。该差异包括不同后端的采样和浮点计算差异。线性合并另有前述四份原始 EXR 的高精度对照。

### 早期直写与并发发布

使用归档中未改的 0.3.1 采样和直接存储函数，在相同 Barbershop 快照上每台各跑 2 个样本，同时保留 Render Result 本地写入和普通复制的对照文件。台式机直接写入 107,952,800 字节，通过独立解码，44 个通道的全部像素与普通复制相同。笔记本直写只留下 **4,096 字节**，旧版头部检查仍给出成功回执，独立 OpenEXR 解码器报损坏。笔记本同次渲染的本地保存与普通复制得到 108,078,989 字节，源目标 SHA-256 相同，44 通道可解码。历史成功版的整帧采样行为可复用，它的直写与仅查头部的做法不足以保障本次现场完整性。

在两台 Worker 上并发向同一目标发布相同的 2 MiB 文件，一台完成首次发布，另一台复用相同哈希。随后两台都尝试写入不同内容，两次均报告冲突，已发布内容的哈希保持一致。

### 动画与迁移

实机默认动画按生成的帧列表完成第 1、3、5、7 帧。显式勾选逐帧协作时，第 1、3 帧各收到 24 个样本。将这两帧与对应原生整帧的 PNG 逐分量比较，最大差值均为 1，99 百分位均为 0。

另外测试了 Blender 官方演示素材。从 Manager 直接加载旧版 Monster、Barcelona 的原始文件时，中文和英文 Blender 在文件版本迁移过程中生成了不同的着色器节点名，触发场景一致性检查。两台实际电脑上分别采集到了中文与英文的 Mix 或 Displacement 节点名。本版正常提交时会先在提交机写一份快照。以 zh_HANS 和 en_US 分别启动隔离的 Blender 进程，两份旧工程各自的原始校验值确实不同，同一份提交快照在两种语言下的校验值均相同。保留一致性检查以拒绝实际设置不同的贡献。

复核本项可运行 `python tests/integration/snapshot_locales.py --blender <blender.exe> --runtime <运行时目录> --original <旧工程> --snapshot <对应任务快照> --output <验证.json>`。本次使用的公开 Monster 为 1024 × 1024、1024 样本，Barcelona 原版为 1280 × 720、JPEG、启用渲染区域。归档中没有历史修改过的两份工程。Barcelona 的公开原包还缺少一份水面凹凸贴图，原生与分发对照沿用相同素材状态。[Blender 官方演示文件](https://www.blender.org/download/demo-files/)

### 公开场景快照的现场结果

下面均为当前版本生成的快照。表中 wall time 从 Manager 第一个任务激活开始，像素误差使用同一快照的原生参考。设备变动只在该次测试进程中设置。

| 测试 | 结果 | 实际分配或路线 | 耗时 | 8 位图像误差 |
|---|---|---|---:|---|
| Monster，两机纯 GPU | 已出图 | OPTIX 564、ONEAPI 460 样本（合计 1024） | 45.45 秒 | RMS 0.282，P99 1，最大 21 |
| Monster，笔记本 CPU + GPU、台式机纯 GPU | 已出图 | OPTIX 516、ONEAPI 508 样本（合计 1024） | 54.40 秒 | RMS 0.280，P99 1，最大 30 |
| Monster，单机原生参照 | 已出图 | 原生整帧 | 60.89 秒 | 参照图 |
| Barcelona，保留渲染区域 | 已出图 | 原生整帧 | 51.06 秒 | RMS 0.169，P99 1，最大 8 |
| Barcelona，单机原生参照 | 已出图 | 原生整帧 | 37.47 秒 | 参照图 |

从两机纯 GPU 切为混合配置后，笔记本增加 CPU，只在该节点重测 64 个样本。台式机沿用原有实测速率，额外测速样本为 0。两组任务都保留原来的 1024 总样本预算。

Monster-gpu-snapshot 的分配记录为 `calibration`。各节点理由为 `project_changed`、`project_changed`。

Monster-mixed-snapshot 的分配记录为 `calibration`。各节点理由为 `hardware_changed`、`history_hit`。

### 台式机单独渲染 Barbershop

同一快照、同一保存设备组合。通过 Manager 指定台式机单独执行原生整帧时，Cycles 最后记录到 325 / 800 样本，随后给出 `oneAPI memory operation error: UR_RESULT_ERROR_UNKNOWN`，Blender 退出码为 3221226505。此时尚未进入本地保存或共享传输。真实失败任务还用于验证 0.4.4 面板，手动刷新及自动轮询均读到了 Manager 的失败状态。

绕过 Flamenco 和 Node Render Worker，直接启动同一 Blender 后台进程，使用同一快照、oneAPI 与已选 CPU，执行原生 render 调用。此次完整得到 800 样本 PNG，耗时 339.17 秒。与双机历史分配图比较，8 位码值 RMS 为 0.729，P99 为 3，最大差值为 93。该时间是原生调用耗时，与 Manager 表中的整体耗时口径不同。一次成功的原生对照不能说明此前崩溃的根因或证明该配置长期稳定。

随后在同一个 Manager 中新建独立任务，使用与失败任务相同的台式机选择和渲染设置，保持旧失败记录。此次 800 样本原生整帧完成，首任务激活至完成 362.31 秒，提交至完成 378.87 秒。与笔记本原生参照的 RMS 为 0.829，P99 为 3，最大差值为 93。同一路径存在一次成功及一次原生进程失败记录，触发条件尚未查明。

原 Barbershop 工程在测试前后的 SHA-256 一致，公开演示素材和私有渲染文件未打入源码包。

## 后续复核的边界

- Windows 11、Blender 4.4.3、Flamenco 3.9.3 和本次这对 OptiX / oneAPI 设备有实机记录。Linux 和 macOS 的本版运行、Windows 10、Metal、HIP、其他 Blender / Flamenco 构建、跨系统路径映射、NFS、其他 SMB 服务器均未验收。旧版 Linux 记录保留其原有版本号。
- 配置范围包含本场景默认的 CPU + GPU、纯 GPU 与两机配置不同的对照，具体哪项成功以实机表为准。不同设备间逐像素完全相同、长时间连续运行、任意第三方合成节点与所有模拟缓存组合均未得到验证。
- 恢复用例实际终止渲染进程并由替代 Worker 继续，同一物理网络上的共享盘断电、物理拔线、配额耗尽和 GPU 驱动复位尚未测试。坏文件、冲突和持续失败均要求报错，作业只能复用已经验证的贡献。两台 Worker 的原始文件系统错误还不能用来确定内核或驱动根因。
- 本轮实际渲染通过 Manager 的标准提交 API 进入两台 Worker，Manager 临时并列加载了与交付版字节一致的编译脚本。Blender 的磁盘安装、升级、按钮及状态回报在隔离配置中检验。没有在用户工作配置里覆盖插件或逐项人工点击界面。

完整的逐项计时、输出哈希、图像误差、现场失败及本机测试在仓库的 `tests/field_044/`。运行时不依赖测试用的 OpenEXR 和 Pillow。安装 ZIP、Manager JS 和运行时均为 **0.4.4**，源码署名 **Maxümi**，许可证为 GPL-3.0-or-later。
