> 0.4.4 实测记录见 docs/VALIDATION_0.4.4.zh-CN.md。以下为先前版本的资料。

# Validation report — 0.4.3

This release replaces direct shared-disk image writing with local staging and verified publication for Node Render-managed artifacts. The field log showed an OpenEXR writer error before the scanline validation exception. The tests reproduce incomplete saves and interrupted transfers without claiming to identify the original Windows storage failure's underlying cause.

The following results were executed against the exact installation ZIP or its verified extracted runtime. They are correctness and recovery checks, not a physical render-farm speed benchmark.

## Tested package and environment

- Installer: `node_render-0.4.3.zip`, **122,726 bytes**.
- SHA-256: `c8b518cb326043a0959a3419c15f1cc8d70ac5e9c72a07161da3196df5a8c16e`.
- Renderer: Blender **4.4.3**, build **802179c51ccc**, Linux x86_64 CPU.
- Extension integration: official Flamenco **3.9.3** add-on from commit `6f0311eae5cf183132811da3d8941532c67b4f90`.
- Independent EXR comparison: OpenEXR **3.3.2**, used only by tests; users need no additional Python packages.
- All 19 packaged code/manifest files match the source being delivered. Deployment checks verified all 12 runtime files, including storage, image I/O and native EXR container validation.

The [release acceptance record](../tests/release_acceptance_043.json) binds the installer to its code hashes and results. Dates in the summary use America/Vancouver; raw render logs retain their recorded clocks.

## Executed checks

| Check | Result | Evidence |
| --- | --- | --- |
| Python contracts | **180 tests passed**, none skipped in the final run with the independent EXR test dependency | Reproducible `tests/test_*.py`; acceptance record |
| Manager compiler | **15 test groups passed** | `tests/test_compiler.js`; acceptance record |
| Local save and shared-transfer failures | **7 actual Blender cases passed** | [local_io_043_results.json](../tests/integration/local_io_043_results.json) |
| Native output compatibility | **13 actual Blender cases passed** | [native_outputs_043_results.json](../tests/integration/native_outputs_043_results.json) |
| Output-channel and numerical regressions | **20 actual Blender cases passed** | [merge_output_contract_043_results.json](../tests/integration/merge_output_contract_043_results.json) |
| Scene workflows and learning | **18 actual Blender cases passed: 16 cooperative, 2 native** | [workflow_043_results.json](../tests/integration/workflow_043_results.json) |
| Reassignment and committed checkpoints | All controlled recovery cases passed | [reliability_043_results.json](../tests/integration/reliability_043_results.json) |
| Exact ZIP installation | Public Blender operators, isolated preferences, discovery fixture, snapshot and paths passed | [installation_043_results.json](../tests/integration/installation_043_results.json) |
| Runtime deployment | All 12 deployed files matched; repeat deployment reused the verified package | [deployment_043_results.json](../tests/integration/deployment_043_results.json) |

These groups overlap intentionally; they are not summed into a claim about independent production scenes.

## Save and transfer fault results

Real Cycles rendering was instrumented to count actual render callbacks. Failures were injected at save/validation and filesystem boundaries, not only into mock planning functions.

| Injected condition | Observed behavior |
| --- | --- |
| First local save returns but leaves a truncated EXR | One render, two save attempts; valid checkpoint after the second save |
| Both save attempts leave incomplete EXRs | No completed checkpoint, receipt or published image |
| Copy interrupted after 100 bytes | One render, two transfer attempts; no partial final filename |
| Every transfer attempt fails, then the same task retries | Valid local EXR and manifest retained; one render across both attempts; original hash and render timing preserved |
| Worker, profile or immutable configuration changes | Distinct local scopes; no cross-configuration cache reuse |
| Native complete-frame PNG transfer fails | One render across the original task and retry |
| Final merged-image publication fails | One sample merge and one composite across the original task and retry |

Portable storage tests additionally inject checksum mismatch, short writes, flush failures, transient/exhausted rename errors, lost rename acknowledgements, immutable-destination conflicts, source disappearance and corrupt caches. They check preservation of the original local result and an existing valid destination. Windows drive classification is mocked against the native volume/drive-type interface; it was not executed on Windows.

The save API is not assumed to raise every encoder error. Completed local data must pass validation before a manifest is accepted, and a shared result must match its SHA-256 before its checkpoint is committed. Lock and generation tests prevent a superseded attempt from contributing twice.

## Native output and scene preservation

The 13 cases include PNG 8-bit, PNG 16-bit, JPEG, single-layer HALF/PIZ EXR, multilayer HALF/PIZ EXR, separate stereo PNGs, a cropped render border, a compositor File Output node, a two-frame sequence, stereo and crop local-save retries, multiview 32-bit ZIP EXR, and a Viewer-only compositor.

Sixteen primary image files and the tested File Output side image matched independently rendered reference pixels. Bit depth, EXR channel type, compression, stereo suffixes, crop dimensions and all 30 channels of the multiview EXR were preserved. All 13 completed-task retries rejected an injected attempt to rerender, proving reuse of their completed output records.

Blender 4.4.3 cannot re-encode every native multiview Render Result using the generic image-save API. An injected stereo local-save failure therefore performs one additional native render, for two calls in total. A cropped single-view save failure resaves the existing result with one render call. A repeated native render is excluded from throughput learning. Network transfer retry of a validated file does not rerender it.

The Viewer-only fixture confirmed Blender can save the native result without a connected Composite node. Eligibility now selects native rendering before cooperative work is allocated, instead of failing at final compositing.

## EXR integrity and numerical scope

The scanline reader validates required attributes, channel definitions, the complete offset table, zero/unwritten entries, bounds, duplicate/overlapping blocks, expected logical row positions, compressed lengths and ZIP stream completion. Independent OpenEXR read/write tests verify NONE, ZIPS and ZIP in increasing and decreasing physical row orders. Transform output is normalized to increasing order without flipping pixels.

The native container validator checks all payload blocks are present for the ten native codecs exercised by the independent library, including HALF/FLOAT/UINT and non-zero data windows. It records `pixel_payload_decoded: false` when only container structure was validated. It does not mislabel PIZ/DWA structure checks as a full pixel decoder. The cooperative 32-bit ZIP path decodes its pixel blocks and validates required radiance.

The 20 output-contract cases preserve the 0.4.2 repair. Real 44-channel Cycles EXRs with unequal 7 + 25 sample counts receive controlled auxiliary NaNs, unused Infinity, required Combined/guide anomalies and missing required channels. Beauty-only output ignores unused bad auxiliary channels; required bad radiance fails before commitment. Requested multilayer channels and valid depth sentinels survive. Original EXR hashes remain unchanged. Native Blender image/compositor comparisons provide an independent check of custom ZIP operations.

## Learning, balancing and checkpoint recovery

The workflow set includes diffuse, glass, participating volume, transparent film, multiple View Layers, AOV, requested direct/indirect light passes, multilayer EXR, OpenImageDenoise, dotted layer names, packed images, adaptive fallback and an animation frame.

Five additional runs verify cold learning, direct reuse, a second Worker starting 13 seconds late, a changed hardware profile and a major camera cut. Warm and delayed-warm jobs used history with two production intervals and no new pilot. Changing one profile calibrated only that Worker; the camera cut triggered fresh calibration. Pilot samples remained part of the requested total.

All compared standard workflow PNGs matched the reference in these fixtures. Learning and checkpoint-recovery PNGs differed by at most one 8-bit code value, within the existing two-code-value tolerance. Linear EXR comparisons use the recorded per-channel floating-point tolerances, including normalized light-pass reconstruction; this is not a byte-identical-file claim.

Controlled process failures also verified reassignment to another logical Worker, committed-task and merge idempotency, replacement of a damaged published output, corrupt source rejection and reuse of a completed pilot with its original producer attribution. The checkpoint case retained exact coverage of all 128 samples.

## Installation and user workflow

The exact ZIP was installed in an isolated Blender extension repository under its actual `bl_ext` namespace. Tests executed registration, disable/re-enable, the public **Install Manager Component** operator, scoped performance reset, output defaults inherited by new projects and a new Blender process, project overrides, snapshot preservation and relative asset paths.

A local HTTP fixture tested rejection of the old component marker, acceptance after component installation, and Worker enumeration. This is not a live Flamenco Manager scheduling test. Historical real Manager/Worker tests remain separately labelled. Upgrade uses Blender installation and the existing Manager component operator; it adds no PowerShell step or cache-path configuration.

## Reproduction

Run from the source root. Actual-render scripts accept `--runtime` to test an extracted installer instead of the working tree.

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
node tests/test_compiler.js
python3 tests/integration/local_io.py --blender /path/to/blender --runtime /extracted/runtime --output /tmp/local-io
python3 tests/integration/native_outputs.py --blender /path/to/blender --runtime /extracted/runtime --output /tmp/native-outputs
python3 tests/integration/merge_output_contract.py --blender /path/to/blender --runtime /extracted/runtime --output /tmp/output-contract
```

Host-side native-output/workflow comparisons use the test-only OpenEXR, NumPy and Pillow dependencies. The final 180-test run included independent OpenEXR tests; without that optional dependency, those tests are explicitly skipped.

## Limits and historical evidence

- No physical Windows/macOS execution, GPU backend test, SMB/NFS fault or power-loss test was performed for this installer on this host.
- Logical Workers share one Linux validation host; results do not certify physical multi-computer speed or device utilization.
- Small deterministic fixtures do not establish every production scene, simulation cache, third-party extension or future Blender release.
- Local reuse after exhausted transfer is limited to the Worker holding that file. Another Worker can reuse accessible validated shared checkpoints.
- User-authored compositor File Output destinations retain native behavior and are not part of the primary result's atomic publication manifest.
- Required non-finite radiance remains an error; missing-asset warnings remain advisory. Neither finite pixels nor successful saving prove all assets are visually correct.
- No uniform speedup or exactly simultaneous completion is claimed.

Prior evidence remains in [TESTING_0.4.2.md](TESTING_0.4.2.md) and [TESTING_0.4.0.md](TESTING_0.4.0.md). It is not counted as newly executed 0.4.3 verification.
