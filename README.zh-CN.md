# Node Render

**自动分配渲染任务，减少机器空等的时间，更充分地利用每台电脑的算力。**

在 Blender 里，你可以从 Flamenco 渲染农场中一次选取最多 32 台电脑。Node Render 会测量每台电脑渲染当前 Cycles 场景的速度，让快机器多算一些，慢机器少算一些，尽量让配置不同的电脑在相近的时间完成任务。

[下载 0.4.5 公开测试版](https://github.com/maxumixyz/node-render/releases/download/v0.4.5/node_render-0.4.5.zip) · [安装与升级](docs/UPGRADE_0.4.5.zh-CN.md) · [English](README.md) · [参与开发](CONTRIBUTING.md)

**从 0.4.4 升级时**，请同时更新插件和 Manager 组件。新提交的任务会使用修复版，避免 Windows 控制台遇到中文路径时中断文件重试。

## 自动分配能节省多少时间

在一次 Barbershop 实测中，同样两台电脑渲染同一帧、同样总计 800 个样本，**自动分配比平均分配节省了 30.6% 的作业时间**。速度更快的笔记本多承担了 194 个样本，两台电脑的采样耗时差距从 107.13 秒缩小到 8.67 秒。

| 分配方式 | 笔记本 | 台式机 | 作业总耗时 |
| --- | ---: | ---: | ---: |
| 平均分配 | 400 样本 · 65.41 秒 | 400 样本 · 172.54 秒 | 212.99 秒 |
| 依据历史测速自动分配 | 594 样本 · 90.23 秒 | 206 样本 · 98.90 秒 | **147.77 秒** |

两台电脑并行采样，作业总耗时还包括传输和合并。这个场景用笔记本单独渲染耗时 138.22 秒。下方列出了不同场景的单机和双机对照。

## 多台电脑如何分工

- **自动调度**。插件核对每台电脑的设备配置，复用仍适用的历史测速记录。需要重新测速时，测得的样本也会用于最终画面。
- **静帧**。各台电脑分别渲染整幅画面的不同采样区间。调度器以尽量同时完成为目标分配样本，插件在合并前检查所有区间是否完整覆盖目标样本数。
- **动画**。每台电脑完成一帧就领取下一帧，快机器自然会多渲染几帧。勾选 **Share Each Frame** 可让多台电脑合作渲染同一帧。动画输出为图像序列。

每台电脑都需要独立容纳完整场景。自适应采样、Cryptomatte 等设置可能需要使用 Blender 原生整帧渲染，面板会显示原因。参见[兼容性说明](docs/COMPATIBILITY.md)。

## 第一次渲染

使用前需要搭建好 **[Flamenco](https://flamenco.blender.org/) 渲染环境**，包括官方插件、Manager、每台电脑上的 Worker，以及所有节点都能访问的共享存储。

1. 先确认普通 Flamenco 任务可以完成。各节点使用相同的 Blender 构建，提交端开启 **Allow Online Access**。
2. 在 Blender 中选择 **Install from Disk**，安装并启用 `node_render-0.4.5.zip`。
3. 打开 **渲染属性 → Node Render → Advanced → Install Manager Component**，选择 Manager 程序所在文件夹，刷新电脑列表。
4. 勾选电脑，设置共享输出文件夹，选择 **Current Frame** 或 **Animation**。点击 **Check Setup**，检查通过后点击 **Submit Render**。

## 什么时候双机会更快

以下为 0.4.4 的实测结果。两台实机均运行 Windows 11、Blender 4.4.3 和 Flamenco 3.9.3。笔记本使用 RTX 3070 Ti Laptop GPU（OptiX），台式机使用 Intel Arc A750（oneAPI）。每个数字来自一次实测，从第一个任务开始执行计时，到整个作业完成为止。[自动化测试](tests/test_compiler.js)覆盖了最多 32 台电脑的任务生成，更多台电脑同时渲染仍待实机验证。

| 场景 | 笔记本单机 | 双机 | 节省时间 |
| --- | ---: | ---: | ---: |
| Monster · 1,024 样本 | 60.89 秒 | 45.45 秒 | 15.44 秒 |
| Barbershop · 800 样本 | 138.22 秒 | 147.77 秒 | −9.55 秒 |

单机对照均启用 CPU 和 GPU。Monster 双机使用纯 GPU，Barbershop 双机均启用 CPU 和 GPU 并复用测速历史。加载、传输和合并的额外时间有时会超过并行采样节省的时间。

**已知限制**。台式机单独渲染 Barbershop 时出现过一次 oneAPI 错误，重试成功，原因仍待确认。Barbershop 原工程和快照均缺少相同的六份贴图。其他操作系统、更多显卡后端及长时间连续渲染仍需验证。

[实测数据](tests/field_044/windows_jobs.json) · [失败记录](tests/field_044/failed_cases.json) · [完整验证报告](docs/VALIDATION_0.4.4.zh-CN.md)

## 一起开发

欢迎分享其他硬件组合的计时对照、提供最小复现场景，或者提交代码。优先关注跨平台验证、简化部署和降低传输耗时。可以[提交问题](https://github.com/maxumixyz/node-render/issues/new/choose)，也可以阅读[贡献指南](CONTRIBUTING.md)和[构建步骤](README.md#build-and-test)。

维护者 [Maxümi](https://github.com/maxumixyz) · [GPL-3.0-or-later](LICENSE) · [项目致谢](NOTICE.md)
