# Validation report — 0.4.2

This release repairs the merge failure where unused auxiliary light passes contained non-finite values while Combined remained valid. The acceptance checks below exercise that failure and its boundaries. They are correctness checks, not a performance claim for a physical render farm.

## Executed checks and evidence

| Check | Executed scope | Record |
| --- | --- | --- |
| Output-channel regression | 20 cases against the exact installation ZIP in real Blender 4.4.3, Linux CPU; generated 44-channel Cycles sample EXRs with controlled NaN/Infinity injection, native image decoding, compositor output and actual Worker commitment checks | [merge_output_contract_042_results.json](../tests/integration/merge_output_contract_042_results.json) |
| Renderer workflow comparison | 13 cases: 11 cooperative and 2 native; diffuse, glass, volume, transparent film, multiple layers, AOV, requested light passes, multilayer EXR, dotted layer names, packed texture, adaptive fallback and an animation frame | [workflow_042_results.json](../tests/integration/workflow_042_results.json) |
| Exact installation ZIP | Blender extension install-file, enable/disable/re-enable, official Flamenco 3.9.3 add-on adaptation, real Blender operators, saved preferences, snapshot and output-path handling; ZIP code hashes matched the source being delivered | [installation_042_results.json](../tests/integration/installation_042_results.json) |
| Independent fixture decoding | OpenEXR 3.3.2 independently found 44 channels, the expected 12 × 7 auxiliary NaNs, and finite Combined data | [independent_exr_042_results.json](../tests/integration/independent_exr_042_results.json) |
| Checkpoints and controlled failures | Actual Blender processes: failed attempt reassignment, checkpoint reuse with original producer attribution, repeated merge, damaged final output replacement, and corrupt source rejection | [reliability_042_results.json](../tests/integration/reliability_042_results.json) |

The actual renderer is Blender **4.4.3**, build **802179c51ccc**, running on a Linux x86_64 CPU. The installation and targeted regression records identify the same tested ZIP: SHA-256 `1073741df2bc85d2e778d87bffc457b17fde6d7bc2e2b1f571deab2201e289ca`, 108,743 bytes. All portable Python and JavaScript suites remain reproducible with the commands below; their scope includes planner, history, state, path and compiler contracts.

The final portable checks passed **120 Python tests** and **15 JavaScript compiler groups**. The consolidated [release acceptance record](../tests/release_acceptance_042.json) identifies the exact package and current evidence. Controlled checkpoint recovery preserved all 128 samples; its saved PNG differed by at most one 8-bit code value from the native reference, within the existing two-code-value tolerance.

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
node tests/test_compiler.js
```

## What the targeted regression establishes

The fixture renders real Cycles subsets over an 80 × 64 image, with unequal 7 + 25 sample contributions. It injects seven NaN values into each RGB component of Diffuse Direct, Diffuse Indirect, Glossy Direct and Glossy Indirect while leaving Combined intact. Additional cases place Infinity in an unused light pass, corrupt a required Combined value or denoising guide, remove required channels, and preserve a native depth sentinel. The evidence records the source channel layout, injected counts and source hashes.

The following behavior passed:

- Plain PNG, disabled compositing, a beauty-only compositor, one input, requested denoising and unused auxiliary Infinity all produced the same saved-image values as their corresponding clean controls. Compared beauty values were identical in these fixtures.
- A requested invalid light pass, invalid Combined or invalid denoising guide was rejected explicitly. Single-input processing did not bypass the check, and a required channel missing from the RGB group was not silently accepted.
- Clean requested multilayer output retained its channels and light-pass values. A depth Infinity used as a native data sentinel was preserved instead of being treated as invalid radiance.
- Original input EXR hashes remained unchanged.
- The actual Worker sample path committed a complete valid sample result despite unused auxiliary anomalies. A required Combined anomaly produced neither a completed checkpoint nor a successful receipt.

Saved PNGs and selected EXR passes are decoded through Blender's native image/compositor path. The numerical comparison does not rely only on the custom ZIP reader used by the implementation.

This fixture reproduces the reported failure structure. It does not identify why a specific GPU produced NaNs in the user's production scene, and it is not a rerender of that scene on the user's hardware.

## Workflow comparison results

The workflow harness ran the shipping rendering and merge functions against native full renders. The compared PNGs matched their native reference pixel values exactly in these small cases. Linear EXR values were compared with the existing absolute and relative tolerances, including the looser relative tolerance required by normalized light-pass reconstruction. The record includes the retained channels and the exact merge method for each case; unused internal channels are intentionally absent from beauty-only merge output.

The animation case verifies a native frame path. It does not establish a new physical multi-node animation throughput benchmark. Historical persistent-session and Manager/Worker tests are documented separately.

## Installation and Manager integration boundaries

The exact package was installed in a temporary Blender extension repository under a real `bl_ext` namespace, with isolated preferences. Tests exercised panel/property registration, disable/re-enable, shared defaults inherited by another scene and another Blender process, scoped performance reset, preview invalidation, snapshot creation and relative texture preservation.

The official Flamenco add-on was taken from upstream **v3.9.3**, commit **6f0311eae5cf183132811da3d8941532c67b4f90**, including its bundled dependencies. The test also executed Node Render's actual **Install Manager Component** Blender operator. A local HTTP fixture verified rejection of the old component marker, discovery of the updated version and Worker enumeration. That HTTP fixture is not a live Flamenco Manager or scheduling test.

Flamenco 3.7+ reloads job compiler scripts on demand. The update flow therefore uses **Install Manager Component → Refresh Computers**, with a Manager restart only if the old component remains visible. The add-on still requires an exact matching component version. See [the source reference](FLAMENCO_INTEGRATION.md#manager-script-refresh-source).

## Limits

- No Windows or macOS execution, physical NVIDIA/Intel/AMD GPU run, or new mixed-backend equivalence claim is made by these tests.
- No physical SMB/NFS share, network failure or power-loss test was executed for this repair.
- Small generated fixtures cannot establish that every production scene or third-party Blender extension is supported.
- A finite Combined channel alone does not prove that scene assets or materials are visually correct. External-asset warnings remain advisory and are separate from this merge defect.
- Required non-finite radiance remains an explicit error; this release does not invent replacement pixel values or hide a renderer failure.
- No universal speedup or perfectly synchronized completion is claimed.

## Historical evidence

The previous 0.4.0 checks, including its 105-test Python gate, 33-case renderer matrix and real Flamenco 3.9.2 experiments, remain in [TESTING_0.4.0.md](TESTING_0.4.0.md). Their original JSON records are retained for traceability. They are not counted as freshly executed 0.4.2 tests and do not certify the current package on untested platforms.
