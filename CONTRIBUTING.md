# Contributing

New hardware results, documentation fixes and code changes are all welcome. If you need a place to start, try the setup guide on a clean farm, test a different pair of GPUs, or measure how much time a job spends on shared storage.

## Send a change

1. Fork the repository and create a branch from `main`. For a large change, open an issue first so contributors can discuss the approach.
2. Keep the change focused. Follow the [build and test instructions](README.md#build-and-test) and add a regression case for a corrected bug.
3. Open a pull request against `main`. Describe the problem, what changed, how you checked it and which environments still need testing.

## Report a problem

Bug reports should identify Blender and Flamenco versions, operating systems, selected Cycles backends, output format, whether the scene used cooperation or fallback, and the relevant task error. A small reproducible scene is more useful than an isolated screenshot of a failed status.

Do not upload private production assets, authentication material, or unreviewed logs containing personal paths. The issue template asks only for information needed to reproduce the issue.

## Development checks

Run the standard-library Python tests and JavaScript compiler tests before proposing a change. Rendering changes also need a real Blender comparison against a complete render. Existing integration fixtures do not need external textures or demo downloads.

Changes that add a pass or Blender version to the cooperative compatibility matrix must include a numerical test for that pass, not only Combined. If native EXR merging has different semantics, retain native whole-frame fallback until a correct implementation is demonstrated.

Performance reports should distinguish project loading, sampling, saving, coordination, merging and end-to-end duration. State the scene, camera/frame, resolution, sample settings, device configuration and repetitions. Preserve equal output quality and avoid presenting one favorable scene as a general speedup.

The authoritative common sources are `addon/node_render/core/learning.py`, `addon/node_render/compat.py` and `scripts/node_render.js`. `tools/build_release.py` synchronizes their deployed copies. Runtime modules live in `addon/node_render/runtime/`.

Contributions are accepted under GPL-3.0-or-later.
