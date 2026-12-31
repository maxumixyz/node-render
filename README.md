# Node Render

**Render one Cycles image on multiple computers, or share an animation frame by frame.**

[Download 0.4.4 · Public Beta](https://github.com/maxumixyz/node-render/releases/download/v0.4.4/node_render-0.4.4.zip) · [Installation](docs/INSTALLATION.md) · [简体中文](README.zh-CN.md) · [Contribute](CONTRIBUTING.md)

I built Node Render to put my desktop to work while my laptop was rendering. The two machines have different GPUs and finish samples at different speeds. Node Render measures that difference and gives each machine a share of the work.

The add-on runs on an **existing [Flamenco](https://flamenco.blender.org/) farm**. You need the official Flamenco add-on, a Manager, a Worker on each machine, and storage they can all access.

## How it works

- **Stills.** Each computer renders a different range of samples across the entire image. For one 800-sample frame, the laptop rendered 594 samples and the desktop rendered 206. Node Render checks coverage and merges both contributions into one image.
- **Scheduling.** Completed calibration samples count toward the final image. The scheduler reuses compatible timing history and checks the current device configuration before assigning work.
- **Animation.** Each Worker takes the next available frame when it finishes. Enable **Share Each Frame** to split samples within a compatible frame. Output is an image sequence.

Each computer must fit the full scene in memory. Settings such as adaptive sampling and Cryptomatte can require native whole-frame rendering. The panel explains why. [See the compatibility table](docs/COMPATIBILITY.md).

## First render

1. Confirm a standard Flamenco job works. Use matching Blender builds on the Workers and enable **Allow Online Access** on the submitting computer.
2. In Blender, choose **Install from Disk**, select `node_render-0.4.4.zip` and enable Node Render.
3. Open **Render Properties → Node Render → Advanced → Install Manager Component**. Select the folder containing the Manager executable. Refresh the computer list.
4. Select the computers, set the shared output folder and choose **Current Frame** or **Animation**. Run **Check Setup**, then **Submit Render**.

## When does a second computer help?

These Windows 11 runs used Blender 4.4.3, Flamenco 3.9.3, an RTX 3070 Ti Laptop GPU (OptiX) and an Intel Arc A750 (oneAPI). Times run from the first active task to job completion, including the final merge. Each cell represents one run.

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
