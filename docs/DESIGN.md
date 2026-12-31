# Node Render 0.4 design

## One computer, one scheduler participant

A node is the actual Flamenco Worker UUID selected in the interface. The renderer follows that Worker's saved Blender preferences. A GPU backend and its enabled CPU/GPU devices form one profile; devices from inactive backends are excluded. We do not split one computer into independently scheduled CPU and GPU Workers.

## Planning contract

The UI and runtime call `history_context()` and `decide_plan()` from the same pure Python module. Context includes project, reset generation, node, hardware/build, settings, camera, frame neighborhood, and bounded scene features. UI contexts use the last confirmed device profile and are labelled provisional. Workers supply the current profile before the actual plan is frozen.

Old timing-version records, changed hardware, reset generations, changed shots/settings, expired observations, short quantized timings, and unstable history have separate reason codes. A small visual/context heuristic cannot detect every possible external asset edit; it is deliberately not advertised as a complete scene oracle.

A node is modeled by `T_i(s) = a_i + b_i*s`: measured fixed overhead plus per-sample Cycles render-phase cost. The integer allocator minimizes the modeled maximum finish time while conserving every sample. Its prediction is conditional on the measured workload; it is not a physical guarantee.

Readiness is bounded. The previous five-second decision could insert an unknown model while a valid node was still loading, triggering unnecessary pilots. The current barrier waits up to 90 seconds for actual registrations. If fewer nodes arrive, the plan contains only verified participants and expands missing slots to zero-length shares. A late task cannot change an already executing sample plan.

## Learning and measurements

One compatible production observation with adequate sample count/duration and precision can enable a direct history plan. For new or changed nodes, a single pilot contains `max(16,min(64,total/(8*active_nodes)))` samples, subject to the minimum job budget. Only missing-cache nodes need pilots. Pilots occupy fixed leading intervals and remain in the final image. Production fills the exact remainder.

Cycles EXR metadata supplies per-view-layer `render_time`, `total_time`, and `synchronization_time`. Layer render times sum to the render phase; timestamps are quantized to 0.01 seconds per layer. This is render-without-synchronization, not an exclusive GPU-kernel stopwatch. The Python call and save/hash/header work are measured with a monotonic clock. Unusable native metadata yields a labelled render-call proxy and cannot claim an exact history hit.

Cold setup already paid by a pilot is not charged again to that node's remaining work. If warm synchronization has not been observed, the current remainder model uses measured I/O and labels that assumption. A warm production call supplies the missing warm-overhead information; a later cold job can use the separately measured cold setup.

History is an append-only collection of bounded atomic JSON observations. Robust fitting favors compatible production measurements, rejects unstable histories, and keeps cross-scene relative priors separate from absolute estimates. Reset increments an atomic generation for project + selected node. Append checks the captured generation under the same scope lock; resetting cannot race an old job into restoring current records.

## Images and passes

Every sample range uses the same scene, final sample budget, seed semantics, resolution and enabled view layers. Output intervals are validated for gaps and overlaps; file hashes, dimensions, channels and sample metadata are checked before a new merge.

Additive passes use the native Cycles merger. Normalized diffuse/glossy/transmission Direct and Indirect passes are first multiplied by their matching Color pass, then merged, then divided once using the Cycles zero-color rule. Missing matching Color passes are enabled internally and removed from final channels when they were not originally requested. The implementation uses a bounded scanline ZIP EXR transformer and Blender's bundled NumPy.

Denoising happens after raw samples are combined. The original compositor is applied where supported. A multilayer EXR with compositor enabled needs its Composite channels as well as raw layers; it uses native rendering until that combined output contract is supported. Cryptomatte, Position/Vector and other guarded cases also retain native behavior. Feature inspection never silently disables requested quality features to force cooperation.

## Recovery

Each task claims an interval slot with an attempt token. Every completed interval is saved to an immutable file, hashed, and checkpointed. A replacement can reuse completed pixels but does not inherit the previous machine's speed as its own. Generation tokens preserve the original producer's history context; reports attribute pixels to their original producer.

Superseded attempts cannot checkpoint or publish. Native frame state validates job/frame/config/render fingerprints before accepting a complete cached image. Durable per-frame reports can be reconstructed after an interrupted report publication. Empty or malformed output manifests do not count as completed images.

Flamenco decides when a process/task is retried on another selected Worker. The runtime does not rewrite farm-wide timeout or blocklist policies. Completed intervals survive; unfinished in-memory samples do not. Permanent input or shared-storage errors need repair.

## Animation

The default animation mode uses persistent Blender sessions sharing an atomic whole-frame queue. A free session claims the next frame, publishes it under fenced ownership, and continues in the same process. Retried sessions recover their unfinished claims. This scheduler reacts to observed completion directly and does not need a separate benchmark before each frame.

Explicit Share Each Frame uses cooperative tasks and barriers per frame. Nearby-frame histories may be reused; camera cuts and substantial feature changes trigger targeted learning. Its extra per-frame launches and merges are reported rather than hidden.

## Integration and files

The companion panel discovers Workers and creates/reuses an exact-selection tag while preserving unrelated Worker tags. Manager compiles ordinary `blender` tasks; there is no unsupported per-task Worker pinning. Actual identity comes from the task API, so retries can move to an eligible node.

The addon delegates asset packaging to the official Flamenco operator through a narrow snapshot-save hook. Each snapshot is unique and preserves the active project and backup settings. Runtime packages are content-addressed and immutable. Explicit bootstrap arguments retain Windows drive/UNC paths and spaces.

A job folder has a readable label plus unique IDs. Receipts use relative paths for cross-platform UI navigation. Local HTML/JSON reports are self-contained, have no external resources, and distinguish per-node monotonic durations from cross-node UTC event timestamps.
