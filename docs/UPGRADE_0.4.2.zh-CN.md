# Node Render 0.4.2 升级说明

## 已经安装 0.4.0 或 0.4.1

等当前任务结束后再更新。旧任务绑定旧运行脚本；请从新版本提交新任务来使用修复。

1. 在提交任务的 Blender 中，用 **偏好设置 → 插件 → 从磁盘安装** 安装 `node_render-0.4.2.zip`，随后重启 Blender，让新代码完整加载。
2. 在 Manager 所在电脑的 Blender 打开 **渲染属性 → Node Render → Advanced → Install Manager Component**，选择 `flamenco-manager.exe` 所在文件夹。
3. 回到 Node Render，点 **Computers → Refresh**，确认已选的电脑和共享输出位置，再点 **Submit Render**。

Flamenco 3.9.3 会按需读取更新后的任务脚本，正常情况下刷新即可；只有仍提示旧版本时才重启 Manager。依据：[官方更新记录中的 3.7 脚本加载变更](https://projects.blender.org/studio/flamenco/src/tag/v3.9.3/CHANGELOG.md)。

Manager 组件仍需更新一次：旧脚本会把 `0.4.1` 写入每个任务，新版本保留了组件一致性检查。整个操作使用界面完成；Worker 的 CPU/GPU 配置、共享盘和历史性能记录沿用已有设置，无需为这次合并修复点击 Reset Performance。

结果仍从 **Latest Submission → Open Output** 打开。重新提交产生独立的新任务目录。

## 这版修复什么

- 普通图片按实际需要的 Combined 与降噪输入合并。未使用的辅助通道先从临时合并输入中去除，然后才执行光照通道处理。
- 支持的合成流程保留其 Render Layers 输出连接所需的通道；多层 EXR 保留用户请求的通道。为了避免误删，合成依赖的判断采取保守策略。
- 实际参与输出的颜色或光照值出现 NaN / Infinity 时明确报出文件、通道和位置。该检查在采样结果提交前进行，并在最终合并时复核。
- 单个样本文件与多个样本文件使用一致的检查，不因省略合并步骤而绕过检查。
- 原始样本 EXR 留存不变；代码不把 NaN 偷偷替换为黑色，不靠减少采样数或关闭用户的合成设置完成任务。
- 保留 0.4.1 的外部图片、链接库缺失提示策略：记录警告，由 Blender 按原生行为处理；共享运行脚本或输出目录无法访问仍会阻止任务。

## 测试边界

本次验证针对合并流程及明确的故障输入。测试记录应以随包提供的实际结果为准。Linux 上的 Blender 验证不能代替用户两台 Windows 电脑、NVIDIA / Intel GPU 与共享盘的实机验收；本版不宣称已经覆盖所有显卡驱动与生产场景。

完整源码、回归测试与安装包一起提供。通常使用只安装小 ZIP；完整 Release ZIP 用于保存源码和阅读说明。
