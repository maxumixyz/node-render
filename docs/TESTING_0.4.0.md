> Historical evidence for 0.4.0. These records are retained unchanged and are not a claim that the 0.4.2 repair has been tested on Windows, NVIDIA, Intel, AMD or macOS. The 0.4.2 targeted regression results are recorded separately.

# Validation report — 0.4.0 Beta

This report separates unit checks, actual renderer comparisons, installed-extension checks and real Flamenco integration. Two logical Workers on one host do not establish two-computer speedup. The JSON evidence records tested source snapshots and the scope of later targeted reruns.

## Portable checks

The final release gate passed **105 Python tests** and **15 JavaScript compiler groups** on Linux. Reproduce them with:

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
node tests/test_compiler.js
```

The Python suite covers allocation optimality and sample conservation; exact history matching and timing quality; one-shot generation resets; active-backend selection; late or missing registrations; immutable checkpoints and stale-attempt fencing; retry attribution; native output fingerprints; report reconstruction; persistent animation claims; safe shared paths; official-addon adaptation; and snapshot preservation.

The compiler groups cover 1, 2, 3 and 32 selected nodes, persistent and cooperative animation topology, stepped and negative frame ranges, UUID validation, bounded command-line payloads, Unicode and quotes, version checks, submission receipts and source/bundled-script parity. Final counts and packaged hashes are recorded in the release acceptance receipt.

The CI workflow defines Linux, Windows and macOS portable tests. Only Linux execution is claimed here; defining a workflow does not mean its other operating systems have run.

## Actual Blender comparisons

Environment: **Blender 4.4.3**, build **802179c51ccc**, Linux x86_64, CPU, four threads per process. Separate Blender processes act as two logical nodes on one physical host. Scene fixtures use 80 × 64 pixels; learning fixtures use 384 × 256. These are correctness checks, not production performance benchmarks.

**33 worker-pipeline cases passed: 25 cooperative and 8 native.** The harness renders a complete reference, renders contributions through the shipping runtime, merges them, runs the original compositor and compares the result. Cases cover diffuse, metal, glass, volumes, transparency, depth of field, motion blur, panoramic and orthographic cameras, packed textures, multiple View Layers, AOVs, light groups and normalized light passes. Native cases verify adaptive sampling, Position, stereo, compositor-only output and multilayer configurations requiring whole-frame rendering.

Scene PNGs matched their complete-render references exactly in pixel values. Five 128-sample learning comparisons differed by at most **one 8-bit code value**. Every compared EXR channel met `atol=5e-6, rtol=5e-6`; normalized light passes use `rtol=2e-5` after float32 reconstruction. High-valued depth channels can have a larger absolute difference while satisfying relative tolerance. These observations are for this Blender/CPU fixture matrix, not arbitrary mixed-GPU results.

Evidence: [validated_results.json](../tests/integration/validated_results.json). Reproduction: [tests/integration/README.md](../tests/integration/README.md).

### Light passes and EXR fidelity

Nine independent material/camera cases render the same 32-sample sequence as unequal **7 + 25** subsets. Direct/Indirect diffuse, glossy and transmission passes are converted back to additive light before merging and normalized afterward using the matching color pass. Black colors and individual zero color channels are included. Unrequested internal color channels are removed.

An independent OpenEXR reader checks all channels. The runtime ZIP decoder/encoder also passes lossless-value roundtrips. The proof recorded a maximum naive-averaging error of about **1.454893**, versus a corrected maximum absolute error of **9.5367e-6** across these fixtures. Combined-image correctness alone was not a sufficient acceptance criterion.

A 32-bit ZIP multilayer case preserves all 55 expected channel names. Native fallback preserves Composite channels, denoising and requested half-float/PIZ output. Evidence: [light_pass_results.json](../tests/integration/light_pass_results.json), the scene matrix and [COMPATIBILITY.md](COMPATIBILITY.md).

### Timing and history reuse

The timing check used two actual Cycles View Layers. Their native render-phase metadata summed to 5.98 seconds, compared with a 6.00047-second render API call and a separate 0.03334-second save. Metadata is quantized; the two-layer uncertainty bound was 0.02 seconds. The planner records the timing source and rejects observations too small or unstable for reliable reuse.

Five actual learning cases verify:

1. Cold start: one 16-sample pilot and one production portion per node, with all 128 samples included in the final image.
2. Warm start: two production portions, no calibration portions.
3. Second node starting **13 seconds later**: actual readiness, retained history plan and no new pilot.
4. One changed hardware profile: measure only that node again.
5. A substantial camera cut: measure both nodes again.

Each warm/change branch begins from a separate copy of real cold-production history. This isolates the changed variable from unrelated short-run load variation on the shared CPU. The planner may recalibrate when measurements are unstable; AUTO does not suppress all future measurement.

Feature checks cover small-change reuse, large material/light/geometry/camera/DOF changes and bounded serialization. A fixture with 5,382 numeric material parameters produced 508 feature items, a 20,476-byte context and a 19,821-byte observation, below the 65,536-byte limit. This remains a heuristic, not an exhaustive dependency hash.

Evidence: [timing_results.json](../tests/integration/timing_results.json), [feature_results.json](../tests/integration/feature_results.json).

## Recovery and completion

Actual Blender recovery checks passed for task failure and reassignment, committed-task replay, repeated merge, rebuilding a corrupted final image and rejecting a corrupted source EXR. A failure after a completed pilot verifies that a replacement reuses the exact original bytes and checksum, retains the original producer, and renders only the unfinished portion. Sample intervals remain complete and non-overlapping.

Portable tests also verify that a replacement does not learn another machine's pilot speed as its own; obsolete attempts cannot replace checkpoints; missing reports can be reconstructed from committed native output without rerendering; empty or invalid publication records are rejected; and partial animation reports do not announce completion.

These controlled process-level failures are distinct from physical power loss, SMB/NFS failure or delayed network writes. Flamenco owns retry scheduling, timeout policy and Worker availability. Unsaved samples from an abruptly stopped render call require recomputation.

## Installed extension and official Flamenco integration

The extension is tested under a real `bl_ext` namespace in Blender 4.4.3. Acceptance covers enable/disable/re-enable, persisted shared defaults, canonical estimates, scoped reset, preview invalidation, copied output paths and a unique submission snapshot. Original file bytes, active filepath, dirty state, backup preference and relative texture resolution are preserved. Headless tests execute the copy-path operator but do not verify an operating-system clipboard.

The farm uses unchanged upstream **Flamenco 3.9.2**, commit `e79b7e7e7984273430c76707868625047776381d`, built into real Manager and Worker binaries. The official 3.9.3 binary could not be retrieved; that exact runtime version is not claimed as tested.

Tests use the installed Node Render interface, official Flamenco submission and BAT resource packing, real Manager job compilation, two real Workers and Blender. Shared and source paths contain spaces and a relative texture is packed. A cold 256-sample still includes calibration; its repeat uses history with no pilot and allocates 125/131 samples, consistent with the UI's rounded 49%/51%. Persistent animation sessions and completion receipts are checked separately.

Actual submission exposed two integration defects: a read-only official-addon version field and an incorrect packed scene path for a snapshot below the project root. The adapter now verifies the version and uses BAT's actual output path. Packing labels are sanitized for Windows.

Only loopback networking is available. The harness bypasses only the multi-computer loopback-address rejection for its logical Workers; production validation remains intact and is separately tested. The Manager API runs without built web assets. This does not certify the graphical Manager UI, a physical network, Shaman transfer or GPU execution.

An additional eight-frame animation at 384 × 256 and 512 samples per frame recorded simultaneous claims by both real Workers. Each Worker completed four frames; their receipts preserved the actual enabled CPU profiles. All eight PNGs, the aggregate report and the submission receipt completed. This demonstrates concurrent queue operation on the test host, not a physical-farm speedup.

Versioned evidence: [installation_results.json](../tests/integration/installation_results.json), [flamenco_results.json](../tests/integration/flamenco_results.json) and [FLAMENCO_INTEGRATION.md](FLAMENCO_INTEGRATION.md). Exact final-package acceptance is separate from earlier source-phase tests.

## Boundaries

- Windows/macOS execution, CUDA/OptiX/oneAPI/HIP/Metal and mixed-backend equivalence require actual hardware validation.
- Mixed-platform shares, SMB/NFS locks and physical network/storage failures remain untested.
- Eligible scenes cooperate on samples. Other supported workflows route to native whole-frame rendering; see the compatibility table.
- Preflight verifies runtime/shared writes, linked libraries and used ordinary file images. It is not exhaustive UDIM, image-sequence, simulation-cache or add-on dependency discovery.
- Small generated fixtures do not establish universal scene compatibility or a speedup on large production projects.
- Historical prototype timings are not new-release performance claims. Use [BENCHMARK.zh-CN.md](BENCHMARK.zh-CN.md) on the actual farm.
