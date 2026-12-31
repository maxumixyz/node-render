# Node Render

**让多台电脑一起渲染一张 Cycles 图片，也可以分工完成一段动画。**

[下载 0.4.4 公开测试版](https://github.com/maxumixyz/node-render/releases/download/v0.4.4/node_render-0.4.4.zip) · [安装与升级](docs/UPGRADE_0.4.4.zh-CN.md) · [English](README.md) · [参与开发](CONTRIBUTING.md)

我做这个插件，是想在笔记本渲染时，让闲着的台式机也帮上忙。两台电脑的显卡不同，渲染速度也不同。Node Render 会测量每台电脑的实际速度，再分配任务。

使用前需要搭建好 **[Flamenco](https://flamenco.blender.org/) 渲染环境**，包括官方插件、Manager、每台电脑上的 Worker，以及所有节点都能访问的共享存储。

## 两台电脑怎么分工

- **静帧**。每台电脑渲染整幅画面的不同采样区间。例如在一次 800 样本的任务中，笔记本完成 594 个样本，台式机完成 206 个。插件检查样本覆盖范围，再把两份结果合成一张图。
- **自动分配**。测速完成的样本计入最终画面。再次提交时，插件核对设备配置，复用仍适用的速度记录。
- **动画**。每台电脑完成一帧后继续领取下一帧。勾选 **Share Each Frame** 可以让多台电脑一起算同一帧。动画会输出为图像序列。

每台电脑都需要独立容纳完整场景。自适应采样、Cryptomatte 等设置可能需要使用 Blender 原生整帧渲染，面板会显示原因。参见[兼容性说明](docs/COMPATIBILITY.md)。

## 第一次渲染

1. 先确认普通 Flamenco 任务可以完成。各节点使用相同的 Blender 构建，提交端开启 **Allow Online Access**。
2. 在 Blender 中选择 **Install from Disk**，安装并启用 `node_render-0.4.4.zip`。
3. 打开 **渲染属性 → Node Render → Advanced → Install Manager Component**，选择 Manager 程序所在文件夹，刷新电脑列表。
4. 勾选电脑，设置共享输出文件夹，选择 **Current Frame** 或 **Animation**。点击 **Check Setup**，检查通过后点击 **Submit Render**。

## 什么时候双机会更快

实测环境为 Windows 11、Blender 4.4.3 和 Flamenco 3.9.3。笔记本使用 RTX 3070 Ti Laptop GPU（OptiX），台式机使用 Intel Arc A750（oneAPI）。从第一个任务开始执行计时，到整个作业完成为止，包含合并时间。每个数字来自一次实测。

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
