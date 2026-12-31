# Node Render 0.4.5 · Public Beta

**Automatic load balancing for Cycles on Flamenco, with a Windows fix for paths and computer names that contain non-ASCII characters.** A console encoding error could interrupt a file transfer retry or prevent a Worker from starting. The Worker now escapes text when a console cannot display it. File paths and data stay unchanged.

[Download the Blender installer](https://github.com/maxumixyz/node-render/releases/download/v0.4.5/node_render-0.4.5.zip) · [Setup guide](https://github.com/maxumixyz/node-render/blob/v0.4.5/docs/INSTALLATION.md) · [中文升级说明](https://github.com/maxumixyz/node-render/blob/v0.4.5/docs/UPGRADE_0.4.5.zh-CN.md)

## Upgrade

1. Let active jobs finish. Install `node_render-0.4.5.zip` with Blender’s **Install from Disk** on each submitting computer.
2. Under **Render Properties → Node Render → Advanced**, choose **Install Manager Component** and select the Manager folder. Refresh computers and run **Check Setup**.
3. Submit a new job to use 0.4.5. Previously submitted jobs retain their original runtime, even on retry. Existing Workers and performance history can stay in place.

## Validation and limits

The regression tests cover the Manager bootstrap, file retries on a narrow Windows console and UTF-8 output. Local Blender 4.4.3 checks on Windows include sample sharing and an animation frame in a directory with Chinese characters.

[Physical two-computer benchmarks and known limits](https://github.com/maxumixyz/node-render/tree/v0.4.5#when-does-a-second-computer-help) come from 0.4.4. We have not repeated the physical farm tests with 0.4.5. The intermittent Intel oneAPI error remains open. Cross-platform core tests do not establish Blender or GPU compatibility.

The full release bundle includes source, tests, documentation and the installer. Use `SHA256SUMS.txt` to verify either ZIP.
