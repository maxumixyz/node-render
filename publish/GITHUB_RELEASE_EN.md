# Node Render 0.4.4 · Public Beta

Use multiple computers for a single Cycles still or let Workers claim animation frames as they finish. Node Render measures each computer's throughput and reuses compatible timing history.

**Install [node_render-0.4.4.zip](https://github.com/maxumixyz/node-render/releases/download/v0.4.4/node_render-0.4.4.zip)** with Blender's **Install from Disk**. You need a working Flamenco farm and shared storage. Install or update the included Manager component under **Render Properties → Node Render → Advanced**, then refresh the computer list.

[Setup guide](https://github.com/maxumixyz/node-render/blob/v0.4.4/docs/INSTALLATION.md) · [中文说明](https://github.com/maxumixyz/node-render/blob/v0.4.4/README.zh-CN.md)

## What changed

- Windows Workers write large files in 64 KiB blocks and verify the copy before publishing it. Failed transfers report the operation and byte offset.
- Short animations now follow the same whole-frame queue as longer jobs. **Share Each Frame** remains optional.
- The panel can show a failed Flamenco job even if Blender exits before writing its final status.

## Tested configuration

Windows 11, Blender 4.4.3 and Flamenco 3.9.3 on a GeForce RTX 3070 Ti Laptop GPU and an Intel Arc A750. Two machines finished Monster faster and Barbershop slower than the laptop alone. A solo Arc render failed once with a oneAPI error and succeeded on retry. Other operating systems and GPU combinations need field testing.

See the [comparison and known limits](https://github.com/maxumixyz/node-render/tree/v0.4.4#when-does-a-second-computer-help). The full release bundle contains source, documentation, tests and the installer. Use `SHA256SUMS.txt` to verify the two release ZIPs.
