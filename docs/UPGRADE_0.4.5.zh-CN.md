# Node Render 0.4.5 安装与升级

本次修复解决了 Windows 控制台无法显示中文等字符时，输出日志可能中断文件重试的问题。只有控制台无法显示的日志行会使用转义格式，实际文件名和路径保持原样。

请先等现有渲染完成。在提交端的 Blender 偏好设置中开启 **Allow Online Access**。需要已有可用的 Flamenco Manager、Worker、共享存储和官方 Flamenco 插件。两台 Worker 应能用各自的普通账户打开同一个共享工程。保存各台 Blender 的 Cycles 设备偏好。

1. 在 Blender 的偏好设置打开扩展菜单，选择 **Install from Disk**，选 `node_render-0.4.5.zip`，启用 Node Render。已有 0.4.x 的电脑可直接升级。
2. 在渲染属性的 **Node Render → Advanced → Install Manager Component** 选择 Manager 程序所在文件夹。插件会备份同名旧脚本。若刷新后仍显示旧版，待现有工作完成后重启 Manager，再刷新。
3. 点击 **Refresh Computers**，勾选电脑，选择 Current Frame 或 Animation，点击 **Submit Render**。动画默认由节点领取完整帧。需要逐帧合算时才勾选 **Share Each Frame**。完成后可在面板打开输出和报告。

升级可继续使用匹配的性能历史。需要重新测量时点击一次 **Reset Performance**。已有任务使用提交时的运行时和快照。保留共享盘上的旧运行时和任务目录，直到相应任务结束。

Windows 发布大文件分块为 64 KiB，保留 flush、fsync、SHA-256 读回、锁和同目录替换。发生传输错误时，Worker 日志记录操作、路径、已传字节数及系统错误。重试原任务能复用同一节点上校验通过的缓存；换机只能复用已上传并登记的贡献。

若 Cycles 进程在渲染中途退出，已登记的任务会在 **Latest Submission** 中显示 Manager 的失败状态。**View Jobs** 可查看最后的原生日志。旧任务继续使用提交时的程序版本，重试 0.4.4 任务仍会执行 0.4.4。升级后请新提交任务，让 Worker 使用本次修复。

0.4.4 的双机实测范围见源码包 `docs/VALIDATION_0.4.4.zh-CN.md`。工具 `source/tools/probe_storage.py` 可独立检查工作账户向指定共享目录传输文件的能力，无需 Blender 或重新渲染。
