# Changelog

## 0.4.5 — Public beta

- Keep file transfers, save retries and Worker startup running when a Windows console cannot display a path or machine name. Preserve original paths in file operations and UTF-8 logs.
- Exercise the actual Manager bootstrap and transfer retries with a strict CP1252 stream. Read report fixtures as UTF-8 on Windows.
- Update the Blender extension and Manager script together. Submit new jobs to use the new runtime. Jobs already submitted keep their original runtime.
- Run required macOS checks on Intel hosts during the Apple Silicon capacity shortage. The manual workflow also offers Apple Silicon.

## 0.4.4 — Public beta

- Publish large files to Windows shares with checked 64 KiB writes, read-back verification and more specific error reporting.
- Handle extended Windows paths and normalize animation paths when short and long names refer to the same directory.
- Keep short animations on the whole-frame queue by default and report calibration wait times.
- Reflect terminal Manager failures in the results panel when Blender exits without a receipt.
- Document physical Windows tests on OptiX and oneAPI, including the outstanding oneAPI failure. See the [validation report](docs/VALIDATION_0.4.4.zh-CN.md).

## 0.4.3 — Local rendering and verified publication

- Stage Node Render-managed render files on the Worker, validate them, and publish through temporary shared files with read-back checks and bounded retries.
- Retain valid local results after failed transfers so a same-Worker retry can avoid discarding finished rendering work. Other Workers use verified shared checkpoints.
- Strengthen EXR structure checks and distinguish unsupported layouts from incomplete or corrupt scanline data.
- Preserve native half-float/PIZ multilayer and multiview outputs. Handle native multiview save failures with one bounded rerender, excluded from throughput learning; verified transfer retries do not rerender.
- Route Viewer-only or disconnected-output compositors to native rendering before allocating cooperative samples.
- Record rendering, local saving, validation and transfer time separately; retain producer timing when a validated cache is reused.
- Preserve 0.4.2 output-dependent light-pass merging, required-channel validation, and 0.4.1 advisory missing-asset behavior.
- Verify runtime deployment bytes, including concurrent-install outcomes. Repair a damaged existing package into a separate directory without changing old job-bound runtimes.
- Verify Manager component writes before replacement and provide explicit errors for malformed Manager discovery responses.
- Keep the whole-computer interface, saved Cycles preferences, learning generations, shared output defaults and native fallback settings.
- Include source, release-specific evidence, installation instructions and fault-injection regressions. Physical Windows/macOS and GPU/SMB certification are not implied by automated tests.

## 0.4.2 — Output-aware merge repair

- Select the image output dependencies before normalized light-pass conversion. Auxiliary passes unused by beauty output no longer abort a valid result.
- Preserve supported compositor dependencies and requested multilayer EXR channels.
- Validate required color/radiance values before accepting a sample interval and again during merge, including the single-input path. Fail with actionable channel details instead of silently zeroing invalid values.
- Keep the original sample files immutable; transform only temporary merge inputs.
- Retain 0.4.1 non-blocking external-asset warnings and existing strict runtime/Manager version checks. Upgrade the Manager component once when installing this release.
- Add targeted malformed-pass regression fixtures; historical 0.4.0 evidence remains separately labeled. No new physical Windows or GPU-backend certification claim.

## 0.4.1 — External asset preflight repair

- Report missing external image/library paths as advisory warnings instead of unconditionally aborting tasks. Blender and Flamenco retain actual dependency handling.

## 0.4.0 — Beta rebuild

- Unified UI/runtime context construction, cache decisions, timing semantics and workload allocation.
- Replaced the five-second unknown-node cutoff with a bounded actual-profile readiness barrier and explicit missing-node behavior.
- Added native Cycles phase timing, metadata precision, separate call/I/O timings and explicit proxy provenance.
- Reduced cold calibration to one retained pilot for each node missing valid history; warm jobs render one production interval per active node.
- Added scoped one-shot performance reset with generation fencing against in-flight writers.
- Added persistent shared-output defaults, per-project overrides, readable unique job directories and actual output/report navigation.
- Added unique job snapshots through the official Flamenco submission workflow without overwriting originals or changing backup preferences.
- Preserved 0.3.1 mapped-drive/UNC/bootstrap fixes, and added frontend/backend component-version checks.
- Filtered reported devices to the active Cycles backend without modifying saved selection.
- Added immutable interval checkpoints, original-producer attribution on recovery, native frame/config fingerprints and crash-safe report restoration.
- Corrected normalized light-pass merging and internal auxiliary-color cleanup.
- Added native fallback for compositor-enabled multilayer EXR to preserve Composite channels.
- Improved scene/camera/material/light/geometry/DOF history-change detection.
- Added local performance reports, honest progress status for incomplete animation, and closed malformed completion-manifest acceptance.
- Expanded logic, compiler, installation, renderer, retry and official integration regressions. See docs/TESTING.md for what was actually executed.

## 0.3.1 — Field path fix

- Loaded the shared runtime via an explicit `--runtime-path` bootstrap and passed `--job-root` independently, preserving Windows mapped/UNC paths and spaces.

## 0.3.0 — Initial beta

- Added whole-computer selection, shared sample cooperation, persistent animation sessions, timing history, scene compatibility routing, durable task state and release packaging.
- Subsequent field testing exposed repeated calibration, overly short measurement intervals, shared-path defaults and output-discovery friction; 0.4.0 addresses those workflows and measurement contracts.
