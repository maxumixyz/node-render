# Compatibility

## 0.4.5 logging update

Worker logs escape characters that a limited console cannot encode. Render paths, filenames and metadata retain their original text. The 0.4.5 update requires the matching Manager script. New jobs use the updated runtime. Previously submitted jobs retain their original runtime.

## Physical farm tests with 0.4.4

Windows Blender 4.4.3 (802179c51ccc) and Flamenco 3.9.3 are the field reference. The release bundle contains the per-case results in `docs/VALIDATION_0.4.4.zh-CN.md`. Linux CPU results supplied with earlier releases are historical. Other Blender versions, macOS, HIP, Metal and other storage servers require independent validation.

Use the same Blender version and build on all computers contributing to one frame. The runtime checks scene, render settings and Blender build before accepting their results. The same settings do not imply bit-identical floating-point arithmetic across every GPU backend.

The historical 0.4.0 rendering evidence is in `tests/integration/validated_results.json`; current repair evidence is recorded separately. Reproducible scene generators and drivers are included in the same directory. These are small, independent test scenes; they do not establish support for every production scene, cache, external renderer extension or driver.

## Output dependencies

Single-image beauty outputs retain Combined and their configured denoising inputs. Supported compositor output retains the conservative union of Render Layers socket dependencies, including links into otherwise disconnected branches. Multilayer EXR retains requested raw channels. Unused passes are omitted only from temporary merge inputs; the original sample files are preserved.

Required color and radiance data are checked for NaN/Infinity before sample commitment and during merge. Invalid requested data remains an explicit error, not an automatic black-pixel substitution. The checks do not impose a blanket finite-value rule on data passes whose native representation may use sentinels.

Node Render-managed files are saved on the Worker, validated, then copied to a unique temporary file beside the shared destination. The transfer is flushed and read back for SHA-256 verification before atomic publication. A valid local result is retained until its shared checkpoint or completion record is committed. The same Worker can reuse it when a transfer retry is necessary. Completed caches are cleaned after commitment.

Cooperative 32-bit ZIP sample files receive full pixel-block decoding and output-dependent numeric validation. Native EXR formats outside that narrow codec/type combination receive complete header, offset and pixel-block structural checks; those checks do not claim to decode PIZ/DWA payloads or establish that every value is finite. Native multilayer EXRs are not rejected merely because Blender's generic Image pixel interface exposes no selected pass. PNG output includes chunk checksum/end-of-file validation, and ordinary image formats also use Blender's native image reader.

Saving a cooperative subset can retry encoding from the existing Render Result without tracing the scene again. Blender 4.4.3 cannot use that generic save API for every native multiview output; a failed local multiview save instead permits one bounded native render retry. Such a repeated render is excluded from per-sample learning. Transferring an already validated multiview result does not require another render.

## Cooperative scene path

The 0.4.0 scene matrix exercises diffuse, glass, metal, participating volumes, transparent film, depth of field, motion blur, panoramic and orthographic cameras, packed image textures, multiple enabled View Layers, a color AOV and a light group. The compositor tests include Glare, a light-pass output and postmerge OpenImageDenoise. The image checks compare the entire output and every stored EXR channel against a native render of the same sample sequence.

All computers use the same global sample budget, seed, frame, original rendering settings and full image resolution. Their sample offset/length intervals are disjoint and must exactly cover the requested budget. A calibration portion contributes to that budget and is reused in the final image.

Blender 4.4.3 writes the global sample count into each subset EXR. The runtime corrects only that fixed-width metadata field before merging. This metadata edit preserves file offsets and pixel data. Combined and additive passes use Cycles' sample-weighted merger. Native first-sample data passes receive inputs in sample-offset order.

### Direct and indirect light passes

Diffuse, Glossy and Transmission Direct/Indirect passes are supported in 0.4.0 through an additional conversion. These outputs have already been normalized by their matching Color pass, so simply averaging them changes the result.

For subset `i`, with sample count `n_i`, normalized light pass `L_i` and matching color `C_i`, the implementation reconstructs additive values `E_i = L_i * C_i`. It merges `E_i` and `C_i` by sample count, then normalizes once using the same zero-channel rule as Cycles. This is performed independently for each enabled view layer and light-pass family. It does not alter Combined.

The Worker temporarily enables a matching Color pass if needed for this calculation. If that pass was not originally requested, its auxiliary channels are removed from the final EXR. No third-party Python installation is required: the conversion uses Python's standard ZIP support and Blender's bundled NumPy. It streams our generated full-frame, single-part, 32-bit float ZIP EXRs; it is not a general-purpose EXR editor.

A separate test renders nine scene variants as 32 samples and as unequal 7 + 25 subsets. It compares the production conversion with the native full render, including black colors and individual zero color channels. The test also demonstrates the error from naive averaging. See `tests/integration/light_pass_results.json` and the reproducible `light_passes.py` driver. Corrections are equivalent within the recorded floating-point tolerances, rather than a promise of byte-identical EXR files. The extra conversion adds disk and CPU work during merge.

### Multilayer EXR and denoising

Cooperative multilayer EXR preserves the requested raw view-layer channels for 32-bit ZIP output when compositing and render denoising are disabled in the original scene. Other multilayer precision/compression settings use native rendering, so the internal merge format does not silently replace the requested output encoding. PNG and other supported single-image outputs run the original compositor once after merge; requested OpenImageDenoise runs on the combined sample result.

A native multilayer EXR with compositing enabled includes an additional `Composite.Combined` layer. Copying only the raw merged layers would lose it. That combination therefore uses native whole-frame rendering. Denoised multilayer output also uses native rendering to preserve both the requested image and its complete pass layout.

## Automatic whole-frame routing

| Scene setting | Reason |
| --- | --- |
| Cryptomatte | Native sample merging does not combine coverage and ID data as required |
| Position or Vector | Their data and weight semantics are not implemented by the cooperative path |
| Shadow-catcher geometry or pass | Specialized ratio and pass behavior requires native rendering |
| Adaptive sampling or a render time limit | A nominal maximum sample count is not a fixed per-pixel contribution |
| An existing sample subset or an effective View Layer sample override | Preserve the user's sampling selection |
| Path guiding or OSL | Additional distribution and backend assumptions are unvalidated |
| Render border, multiview, render stamps, Freestyle or Sequencer | Preserve the original layout and pipeline behavior |
| Foreign-scene, muted, grouped or absent Render Layers compositor input | Preserve native compositor evaluation |
| No active connected Composite output | Preserve Blender's native result, including Viewer-only compositors |
| An active File Output node | Preserve the additional output files and native path behavior |
| OptiX render denoising | Preserve the requested denoiser |
| Denoised multilayer EXR, or multilayer EXR with compositing | Preserve all original channels, including native Composite output |
| Multilayer EXR precision/compression other than 32-bit ZIP | Preserve the requested output encoding |
| Reserved custom AOV names or dots in AOV/light-group names | Avoid ambiguous native EXR channel interpretation |
| Unsupported Blender version family | Avoid relying on unvalidated internal sample and merge behavior |

Dots in View Layer names are supported and exercised by the actual renderer tests. They are parsed from the rightmost pass/channel separators, rather than by splitting the layer name itself.

The compatibility panel reports the reasons for native routing. A single still then usually runs on one computer. Animation can still distribute different complete frames across the selected computers. These decisions preserve the scene's settings; the add-on does not silently remove unsupported passes, lower sample counts or disable requested adaptive sampling to obtain cooperation.

Individual stereo views are published with their native view suffixes. File Output nodes continue to use their own configured destinations; those paths must be suitable for the farm as in an ordinary Flamenco render.

## Timing and history boundaries

Cycles' EXR timing metadata provides a render-phase duration and a separate synchronization duration for each View Layer. Enabled layer durations are summed. The native strings have 0.01-second resolution, so sufficiently short or missing measurements are explicitly marked as render-call proxies rather than presented as accurate sampling measurements. The render-phase duration is elapsed Cycles time, not a hardware-only GPU kernel timer. Image saving, validation and the enclosing Blender render call are also measured separately.

Small material, light and camera changes can reuse history. Large changes to sampled numeric material inputs, light properties, visible geometry summaries, camera pose/FOV or depth of field trigger fresh measurement. Structural material/node-group and geometry changes also invalidate matching records. Feature extraction has bounded storage: it keeps selected important socket values and aggregates the remainder by category. It does not inspect every texture pixel or evaluate every procedural dependency.

Change detection and performance estimates remain heuristic. A shader change outside the retained features, a complex deformation with similar bounds, thermal throttling, driver changes or background work can change the actual render cost. The interface can refresh the selected computers' performance history when needed.

## Operational boundaries

- Each participating computer loads the complete scene. GPU memory is not pooled across computers.
- Required images, linked libraries, simulation caches, fonts and render extensions must be available on every Worker. As of 0.4.1, the preflight checks common file-backed images and linked libraries as non-blocking warnings; it is not a complete dependency validator for every Blender feature. Check the final output when warnings occur.
- Use the existing Flamenco packing and path-mapping workflow. Simulations that depend on earlier frames need appropriate baked caches before frames are distributed.
- Managed render files are staged and validated locally before verified publication to shared storage. Workers need free local disk space. User-authored compositor File Output nodes retain native destinations and behavior.
- The actual shared filesystem must support the locking, atomic replacement and visibility behavior used by the farm. Bounded retries do not repair a permanently disconnected share or failed disk. Local Linux filesystem tests do not certify every SMB or NFS server.
- Failed task retries reuse verified completed shared sample portions. A local result retained after transfer failure can be reused only on the same Worker. A crash in the middle of a portion rerenders that incomplete portion; it cannot recover samples held only in a dead Blender process.
- The Manager and shared folder are trusted parts of the existing render farm. This package is not an internet-facing compute service.
- Animation output is an image sequence. Video and audio encoding are outside this release.
- Render acceleration depends on scene cost, device speed, startup work, shared storage and merge overhead. No uniform speedup or perfectly simultaneous finish is guaranteed.

## Implementation references

The implementation was checked against the Blender 4.4.3 source:

- [Cycles film pass extraction](https://github.com/blender/blender/blob/v4.4.3/intern/cycles/kernel/film/read.h)
- [Cycles color division behavior](https://github.com/blender/blender/blob/v4.4.3/intern/cycles/util/color.h)
- [Cycles native image merge](https://github.com/blender/blender/blob/v4.4.3/intern/cycles/render/merge.cpp)
- [Cycles Blender session and timing metadata](https://github.com/blender/blender/blob/v4.4.3/intern/cycles/blender/session.cpp)
- [Cycles duration formatting](https://github.com/blender/blender/blob/v4.4.3/intern/cycles/util/time.cpp)
- [OpenEXR ZIP scanline representation](https://github.com/AcademySoftwareFoundation/openexr/blob/v3.3.2/src/lib/OpenEXR/ImfZip.cpp)
