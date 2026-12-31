# Node Render

**Reduce idle time across your Blender render farm with automatic load balancing.**

Select up to 32 computers from your Flamenco farm. Node Render measures how fast each one renders your Cycles scene and gives faster machines more work. That helps computers with different GPUs finish closer together and spend less time waiting.

[Download 0.4.5 · Public Beta](https://github.com/maxumixyz/node-render/releases/download/v0.4.5/node_render-0.4.5.zip) · [Installation](docs/INSTALLATION.md) · [简体中文](README.zh-CN.md) · [Contribute](CONTRIBUTING.md)

**Upgrading from 0.4.4?** Update the add-on and [Manager component](docs/INSTALLATION.md#install-or-upgrade) together. Submit a new job to pick up the Windows logging fix.

## Why the split matters

In one Barbershop test, **automatic allocation cut job time by 30.6% compared with an equal split**. The same two computers rendered the same 800-sample frame. Giving the faster laptop 194 extra samples narrowed the gap in sampling times from 107.13 seconds to 8.67 seconds.

| Allocation | Laptop | Desktop | Total job time |
| --- | ---: | ---: | ---: |
| Equal split | 400 samples · 65.41 s | 400 samples · 172.54 s | 212.99 s |
| Automatic with saved timings | 594 samples · 90.23 s | 206 samples · 98.90 s | **147.77 s** |

The machines sampled in parallel. Total time includes transfer and merging. The laptop alone took 138.22 s on this scene. [Compare the single-machine runs](#when-does-a-second-computer-help).

## How it works

- **Automatic scheduling.** Node Render checks each computer's current device settings and reuses compatible timings from earlier jobs. When a machine needs a speed test, its calibration samples contribute to the image.
- **Stills.** Each participating computer renders a distinct range of samples across the entire image. The scheduler aims for a common finish time. Node Render checks that the ranges cover the full sample budget before merging.
- **Animation.** Workers claim the next frame as soon as they finish, so faster machines naturally render more frames. Enable **Share Each Frame** to split samples within a compatible frame. Output is an image sequence.

Each computer must fit the full scene in memory. Settings such as adaptive sampling and Cryptomatte can require native whole-frame rendering. The panel explains why. [See the compatibility table](docs/COMPATIBILITY.md).

## First render

Node Render runs on an **existing [Flamenco](https://flamenco.blender.org/) farm**. You need the official Flamenco add-on, a Manager, a Worker on each machine, and storage they can all access.

1. Confirm a standard Flamenco job works. Use matching Blender builds on the Workers and enable **Allow Online Access** on the submitting computer.
2. In Blender, choose **Install from Disk**, select `node_render-0.4.5.zip` and enable Node Render.
3. Open **Render Properties → Node Render → Advanced → Install Manager Component**. Select the folder containing the Manager executable. Refresh the computer list.
4. Select the computers, set the shared output folder and choose **Current Frame** or **Animation**. Run **Check Setup**, then **Submit Render**.

## When does a second computer help?

With 0.4.4 we tested two physical computers on Windows 11 with Blender 4.4.3 and Flamenco 3.9.3, using an RTX 3070 Ti Laptop GPU (OptiX) and an Intel Arc A750 (oneAPI). Each time below covers one run from the first active task to job completion. [Automated tests](tests/test_compiler.js) check job creation for up to 32 computers. Larger physical farms still need field testing.

| Scene | Laptop only | Two computers | Time saved |
| --- | ---: | ---: | ---: |
| Monster · 1,024 samples | 60.89 s | 45.45 s | 15.44 s |
| Barbershop · 800 samples | 138.22 s | 147.77 s | −9.55 s |

The laptop reference used CPU and GPU. Monster used both GPUs alone for the two-computer run. Barbershop used CPU and GPU on each machine with saved timing history. Loading, transfer and merging can outweigh the sampling time saved.

**Known limits.** The Arc desktop encountered a oneAPI error during a solo Barbershop render. A retry succeeded and the cause is still open. Six texture files were missing from both the original Barbershop project and its snapshot. Other operating systems, GPU backends and extended unattended runs need more testing.

[Run data](tests/field_044/windows_jobs.json) · [Failure cases](tests/field_044/failed_cases.json) · [Validation report in Chinese](docs/VALIDATION_0.4.4.zh-CN.md)

## Get involved

Have a different GPU combination? A timing comparison or a small scene that reproduces a problem helps. [Open an issue](https://github.com/maxumixyz/node-render/issues/new/choose) or [send a pull request](CONTRIBUTING.md). Current areas for contributions include cross-platform tests, simpler farm setup and reducing transfer time.

## Build and test

Use Python 3.11, Node.js and Blender 4.4.3. Run these commands from the repository root in a development environment.

```sh
python -m pip install -r tests/integration/requirements.txt
python -m unittest discover -s tests
node tests/test_compiler.js
python tools/build_release.py --blender "/path/to/blender" --output dist
```

Maintained by [Maxümi](https://github.com/maxumixyz) · [GPL-3.0-or-later](LICENSE) · [Credits](NOTICE.md)
