> Historical 0.4.2 evidence: [targeted output-contract regressions](merge_output_contract_042_results.json), [renderer workflow comparisons](workflow_042_results.json), [exact ZIP installation](installation_042_results.json). The narrative below retains historical 0.4.0 notes where labeled; see [the current validation report](../../docs/TESTING.md) for executed scope and limits.

# Real Blender integration checks

These developer checks generate their own small scenes and run separate Blender processes as two logical workers on one physical host. They exercise the actual Cycles renderer, sample subsets, EXR merger and light-pass conversion, completion records, compositor, OpenImageDenoise, performance history and task retries. They do not contact a Flamenco Manager or validate a network filesystem. The separate Flamenco integration report describes those checks.

## Run

Use Blender 4.4.3 and Python 3.10 or newer. The packages in `requirements.txt` are test dependencies only; end users install the add-on without these packages. Blender already supplies the NumPy used by the runtime.

```sh
python -m pip install -r tests/integration/requirements.txt
python tests/integration/run.py --blender /path/to/blender --work-dir /path/to/new-test-output
python tests/integration/reliability.py --blender /path/to/blender --work-dir /path/to/new-test-output
python tests/integration/light_passes.py --blender /path/to/blender --output /path/to/light-pass-output
/path/to/blender -b -t 4 --python-exit-code 1 --python tests/integration/features.py -- --output /path/to/feature-results.json
/path/to/blender -b -t 4 --python-exit-code 1 --python tests/integration/timing.py -- --output /path/to/timing-output
```

Choose a new work directory for a complete matrix. Reusing a populated learning-branch directory is intentionally not an implicit history reset. The reliability command uses the fixtures produced by the first command and creates separate job directories on each run.

On Windows, quote executable and output paths containing spaces. The harness passes subprocess arguments directly and does not construct shell commands from scene data. `--cases diffuse glass multiple_layers` runs a focused subset. Each Blender subprocess has a 240-second limit; the independent light-pass proof has a 300-second limit. Increase those developer harness limits if a slower test host requires it.

## Scene matrix

The matrix checks:

- Diffuse, glass, metallic and participating-volume materials, including volume direct and indirect passes.
- Transparent film, depth of field, motion blur, panoramic and orthographic cameras, a packed image texture, multiple view layers, a color AOV and a light group.
- Every available EXR channel against a same-sequence monolithic render, plus the final image after the original Glare compositor.
- Postmerge OpenImageDenoise and a compositor using a normalized diffuse-light pass.
- All six normalized diffuse/glossy/transmission Direct/Indirect passes, internal matching Color passes and removal of unrequested auxiliary channels.
- Zero and black color channels, View Layer names containing dots, and raw 32-bit ZIP multilayer output.
- Native whole-frame routing for Position, adaptive sampling, individual stereo views, compositor-only output, composited or denoised multilayer EXR, and 16-bit PIZ multilayer output. The final EXR compression and channel precision are checked as well as pixel values.
- A complete-frame animation render at a frame with motion blur.

The comparison uses `atol=5e-6, rtol=5e-6` for additive and data channels, and `rtol=2e-5` for normalized light passes reconstructed through float32 storage. All compared arrays must be finite. Large depth values can have a larger absolute rounding difference while satisfying the relative tolerance. Final 8-bit PNG pixels may differ by at most two code values. Saved-file byte hashes are not used to compare independently rendered references because metadata can differ.

## Learning and readiness regression

The cold 128-sample render produces one 16-sample calibration portion and one production portion per logical worker. All calibration samples are included in the final image. Learning cases use 384 × 256 pixels so Cycles' hundredth-second timing metadata has meaningful resolution.

The following controlled cases each start from a separate copy of the real history written by that cold production render:

1. Normal warm startup: no calibration; one production EXR per worker.
2. A second worker process starting 13 seconds later: both registrations must be present before the immutable plan is frozen, history must still be used, and there must be exactly two production EXRs without pilots.
3. A simulated hardware-profile revision for the second worker: only that worker requires a new pilot.
4. A large camera cut: both workers require new measurement.

The branches isolate the changed variable. They contain real observations, not fabricated timing values. Branching also prevents unrelated short-run load fluctuations on the shared CPU host from turning a readiness test into a test of history-instability policy. Separate feature checks confirm that small material, light and camera changes retain compatibility while larger material, light, geometry, camera and depth-of-field changes invalidate it. A 160-material fixture checks bounded feature-record size.

## Retry and output integrity

The reliability driver injects an exception after a slot is claimed, retries that task on the other logical worker and verifies the result. It also checks committed-task idempotency, repeated merges, rebuilding a corrupted published output and refusing a corrupted input EXR before publication.

A separate fault is injected after a real pilot has been rendered and checkpointed. On reassignment, the original pilot file and its checksum must be reused unchanged, its producer identity must remain the first worker, and only the unfinished production portion is rendered by the replacement. The merged image and exact sample coverage are compared with the native reference.

These tests simulate process-level task failures through controlled exceptions. They do not simulate a disconnected physical machine, delayed network writes, a failed SMB server or power loss during a filesystem operation.

## Independent normalized-light proof

`light_passes.py` renders nine material/camera variants at 32 samples, then renders the same global sample sequence as unequal 7 + 25 subsets. It invokes the shipping EXR conversion and native merger. It compares every corrected channel to the native reference and records the numerical error from naive averaging for each of the six light passes. Black and single-zero-channel colors exercise Cycles' zero-denominator behavior.

An unchanged decode/re-encode of every subset must also reproduce all original channel values exactly. The EXR reader used to check these values is the independent OpenEXR Python package, not the runtime's own decoder.

## Recorded 0.4.0 validation

| File | Evidence |
| --- | --- |
| `validated_results.json` | 33 actual worker-pipeline cases: 25 cooperative and 8 native, plus retry and feature results |
| `light_pass_results.json` | Nine independent unequal-subset light-pass proofs and no-op ZIP roundtrips |
| `feature_results.json` | Small-change reuse, large-change invalidation and bounded storage checks |
| `timing_results.json` | Two real Cycles View Layers, separate render/save calls and native timing metadata |
| `installation_results.json` | Separate packaged-extension installation acceptance, with its tested version recorded |
| `flamenco_results.json` | Separate Manager/Worker/official-add-on acceptance, with its tested version recorded |

The rendering environment was Blender 4.4.3, build `802179c51ccc`, Linux x86_64, CPU, four threads per process. Scene cases used 80 × 64 pixels; learning cases used 384 × 256. The scene PNGs matched their references exactly in pixel values. The five 128-sample learning comparisons differed by at most one 8-bit code value. Every compared EXR channel met its tolerance. Native multilayer fallback retained the Composite channels and the requested precision/compression.

The results record a final source snapshot and explain which targeted reruns followed later retry, reporting and compatibility-guard changes. They establish the tested renderer behavior and local coordination; they do not establish real multi-host speedup, GPU-backend equivalence, Windows/macOS execution or universal scene compatibility.

All generated scenes and outputs stay in the chosen test directory. Existing user scenes and Blender preferences are not modified.
