# Node Render 0.4.4 · Public Beta

**Reduce idle time across your Blender render farm with automatic load balancing.** Node Render uses measured Cycles render speeds to give faster computers more samples. For animations, each available Worker picks up the next frame.

In one 800-sample Barbershop test on two computers, the scheduler used previous timings to assign 594 samples to the laptop and 206 to the desktop. Job time fell from 212.99 s with an equal split to 147.77 s with automatic allocation, a **30.6% reduction**.

**Install [node_render-0.4.4.zip](https://github.com/maxumixyz/node-render/releases/download/v0.4.4/node_render-0.4.4.zip)** with Blender's **Install from Disk**. You need a working Flamenco farm and shared storage. Install or update the included Manager component under **Render Properties → Node Render → Advanced**, then refresh the computer list.

[Setup guide](https://github.com/maxumixyz/node-render/blob/v0.4.4/docs/INSTALLATION.md) · [中文说明](https://github.com/maxumixyz/node-render/blob/v0.4.4/README.zh-CN.md)

## What changed

- Windows Workers write large files in 64 KiB blocks and verify the copy before publishing it. Failed transfers report the operation and byte offset.
- Short animations now follow the same whole-frame queue as longer jobs. **Share Each Frame** remains optional.
- The panel can show a failed Flamenco job even if Blender exits before writing its final status.

## Tested configuration

We tested two Windows 11 computers running Blender 4.4.3 and Flamenco 3.9.3, with a GeForce RTX 3070 Ti Laptop GPU and an Intel Arc A750. The add-on accepts up to 32 computers per job. We tested larger groups in the job compiler only.

Two machines finished Monster faster and Barbershop slower than the laptop alone. A solo Arc render failed once with a oneAPI error and succeeded on retry. Other operating systems and GPU combinations need field testing.

See the [comparison and known limits](https://github.com/maxumixyz/node-render/tree/v0.4.4#when-does-a-second-computer-help). The full release bundle contains source, documentation, tests and the installer. Use `SHA256SUMS.txt` to verify the two release ZIPs.
