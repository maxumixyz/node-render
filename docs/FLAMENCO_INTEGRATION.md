# Flamenco integration — Node Render 0.4.4

Node Render adds a computer-selection panel, a versioned job type, and a shared rendering runtime to an existing Flamenco farm. Each computer remains one node. Flamenco's official Blender add-on handles asset packaging and submission; Manager and Workers handle Blender processes, task status, and retry policy.

## One-time setup and upgrades

1. Configure Blender, Manager, Workers, and shared storage. Confirm that an ordinary **Simple Blender Render** job works. Each selected computer needs an awake Worker accepting the normal `blender` task type.
2. Enable the official Blender add-on supplied by that Manager, then install and enable `node_render-0.4.4.zip`.
3. Open **Render Properties → Node Render → Advanced → Install Manager Component**. Choose the Manager executable's folder or its `scripts` subfolder. The installer writes `scripts/node_render.js` and backs up a different existing copy.
4. Refresh after updating the Manager component. Flamenco 3.7+ reloads scripts on demand; restart Manager only if an old component remains visible. **Refresh** or **Check Setup** verifies the `runtime_version` marker returned by the Manager's `node-render` job type. The extension, compiler, and runtime must all identify version `0.4.4`.
5. Refresh the computer list, select the computers to use, and confirm the shared output folder. Submit **Current Frame** or **Animation**. **View Jobs** opens Manager; **Open Output**, **Copy Path**, and **Open Report** refer to this submission's result.

The shared output default is stored in Blender Preferences and can be initialized from Manager's shared-storage configuration. **Override for This Project** changes only the current project's output root. Use **Save Preferences** if automatic preference saving is disabled. The output must be writable by the submitter and every selected Worker; a local folder is not automatically shared.

If Manager is on another computer and its executable folder is not shared, copy the included `scripts/node_render.js` there with the file manager. The installer does not remotely administer that computer. No Node Render-specific Worker task types, per-device Workers, or manually entered speed ratios are required.

Use a Manager hostname or IP address reachable from every selected computer. `localhost` refers to the computer running each process and is appropriate only for a farm entirely on that host. Configure the Manager address in the official Flamenco add-on's preferences. Different drive letters, UNC paths, and mixed operating systems require appropriate Flamenco path variables resolving to the same shared storage.

## Submission and project snapshots

The local checks cover the saved project, Cycles engine, camera or active sequencer content, image output format, selected computers, Manager component version, and local shared-folder access. A Worker checks its own access after it starts. Animations are image sequences; a movie output format must be changed explicitly before submission.

The project must have been saved once. Each submission then creates a separate copy:

```text
<project folder>/.node-render-snapshots/<submission UUID>/<original filename>.blend
```

The extension registers `node_render.submit_snapshot`, a subclass of the official add-on's `FLAMENCO_OT_submit_job`. Its save hook calls Blender's save-copy operation with relative-path remapping. Its filesystem-packing completion hook uses BAT's actual output path, because the snapshot sits below the project root. The original file on disk, active project filepath, and backup preferences remain unchanged. The official operator continues the asset-transfer, packing, progress, and job-submission workflow using the snapshot. A project folder that cannot hold the snapshot produces an actionable error.

Submission values are stored in `scene["node_render_submission"]`. The extension selects the `node-render` job type and its restricted Worker tag; hidden job-setting expressions read those values when the official add-on refreshes dynamic settings. The extension does not replace the official asset workflow with a direct job POST. A successful start of the operator means packaging is underway; it does not mean Workers have already validated or rendered the project.

## Runtime deployment and the preserved bootstrap

Runtime packages are immutable and addressed by their content digest:

```text
<shared output>/.node-render/runtime/0.4.4-<content digest>/worker.py
```

All runtime dependencies are staged and read-back verified together. Matching deployments are reused. A changed or incomplete deployment is repaired into a separately verified sibling directory; old job-bound directories are not modified. A concurrent installation is accepted only if its marker and every expected file match. Existing jobs retain their own deployed version during an upgrade.

The 0.3.1 runtime-path correction is preserved. Manager launches Blender with a small `--python-expr` bootstrap that reads `--runtime-path` as an absolute operating-system path, checks the file, and runs it through `runpy`. `--job-root` is also an explicit operating-system path. Neither path is interpreted as a Blender-relative `//` asset path. Paths and JSON configuration are separate command arguments rather than interpolated Python source. This supports spaces and Unicode while allowing Flamenco's normal path mapping.

## Computer selection and actual readiness

Selections use Flamenco Worker UUIDs. Refresh retrieves registered names, statuses, supported task types, and platform details while keeping existing checkbox choices for the same Manager. The advanced area shows the last configuration confirmed by background Blender; it is cached configuration information, not a utilization monitor.

The extension creates or reuses a selection tag derived from the sorted Worker UUIDs. It preserves each Worker's other tags and checks membership before submission. If a matching tag includes an unselected Worker, it creates a new restricted tag. Flamenco's tag API replaces the full list, so simultaneous administrator edits are not transactional. Changing membership during a job changes its routing policy.

Tasks use the ordinary `blender` task type within that selected pool. Each process obtains its actual Worker identity from Manager's task API. This permits another selected computer to run a retried task without requiring exclusive per-computer task types.

For a cooperative frame, registered processes report their current Blender build, scene context, and enabled device profile before the allocation is frozen. The readiness barrier is bounded, with a default of 90 seconds. If not all selected slots are ready by the deadline, only verified registered participants receive work. A task arriving after the plan is frozen receives an empty share; it does not invalidate the plan or duplicate an interval.

The UI preview and runtime call the same planning helper. UI percentages use cached profiles and are labeled estimates; scene changes invalidate the preview. Runtime registrations determine the actual participating configuration. Matching production history can produce one production interval per participant. When measurement is justified, only nodes missing usable history render a reusable pilot; the remaining work is allocated afterward. A changed or recovered producer's saved pixels remain usable, but its measured speed is not assigned to a different computer.

## Single frames, animation, and recovery

Compatible cooperative frames split non-overlapping sample intervals across the whole image. Completed intervals are saved with their producer identity, immutable bounds, and file hashes. The merge validates coverage and compatible image data before publishing. Unsupported scene features route to Blender's native whole-frame renderer with a visible reason.

Ordinary animation uses persistent Blender sessions and a shared queue of complete frames. A session keeps the same Blender process open and claims the next frame after finishing its current one. **Advanced → Share Each Frame** instead cooperates on each compatible frame and can reuse nearby-frame history; it adds per-frame coordination and merge work.

Flamenco controls Worker-loss detection, task failure, retry limits, and reassignment. Node Render does not change these farm-wide policies or promise immediate recovery. Inside the job, attempt tokens fence stale processes, completed interval checkpoints survive retries, and a retried animation session resumes its unfinished claimed frame first. Successful replay of a completed frame reuses the validated output and restores its report if necessary. An interrupted interval that was never saved must be rendered again.

Recovery requires an eligible remaining Worker and accessible shared data. Moving a task does not repair missing assets, invalid scene settings, or broken storage. Very short jobs can be dominated by process startup, Manager scheduling, and image I/O; they are useful correctness checks, not representative hardware speed benchmarks.

## Local staging and shared publication

Managed render artifacts are written and checked on the Worker. They are transferred using unique temporary files, read-back SHA-256 verification and atomic publication to the configured share. Only published valid files enter shared sample checkpoints or completion receipts. Bounded retries handle transient copy/rename failures; local valid files remain available after an exhausted transfer for a same-Worker task retry.

Private local files are not available to another Worker. A reassigned task can reuse only verified shared checkpoints and otherwise must render its unfinished interval. Native File Output nodes still write to their user-configured destinations; those side effects are outside the managed publication contract. The tested OS and fault-injection coverage are recorded separately from physical SMB/NFS behavior.

## Results, reports, and performance history

Each job has a unique output folder:

```text
<shared output>/<project label>/<UTC time>-<submission short ID>-<job short ID>/
    frames/
    report.html
    report.json
```

The full submission and job identifiers remain in metadata. A Worker writes a submission receipt under `.node-render/submissions/`, including paths relative to the chosen shared root. The UI resolves those relative paths using the submitter's local mapping rather than opening another operating system's absolute path. Reports distinguish requested samples, actual producer contributions, measured stages, retries, and current completion status.

Shared profiles and observations are stored under `.node-render/profiles/` and `.node-render/history/`. Cycles render-phase metadata, synchronization/call overhead, and image I/O have explicit timing semantics; unsupported proxy timings and old record versions cannot masquerade as reliable measurements. **Reset Performance** advances the generation for this project and the selected computers once. A late observation from a pre-reset job cannot restore reset history. The reset leaves images, active jobs, and other projects intact.

## API contract

The integration uses Flamenco's version 3 API. The upstream OpenAPI schema remains the authority; current release evidence is recorded in [TESTING.md](TESTING.md).

| Purpose | Method and route | Relevant body or result |
|---|---|---|
| Version | `GET /api/v3/version` | Manager version |
| Worker summaries | `GET /api/v3/worker-mgt/workers` | `workers` array |
| Worker details | `GET /api/v3/worker-mgt/workers/{id}` | Identity, status, platform, task types, tags |
| Shared storage | `GET /api/v3/configuration/shared-storage/users/{platform}` | Local-platform storage location |
| Selection tags | `GET /api/v3/worker-mgt/tags` | Registered tags |
| Create tag | `POST /api/v3/worker-mgt/tags` | `{name, description}`; returns tag ID |
| Update Worker tags | `POST /api/v3/worker-mgt/workers/{id}/settags` | `{tag_ids: [...]}` |
| Check component | `GET /api/v3/jobs/type/node-render` | Job type and `runtime_version` default |
| Submit prepared job | `POST /api/v3/jobs` | Performed by the official add-on workflow |
| Identify running Worker | `GET /api/v3/tasks/{id}` | `worker.id`, `worker.name` |
| Read task progress | `GET /api/v3/jobs/{id}/tasks` | Task states and assigned Workers |

The compiler reads the generated job ID as `job.jobID` and task ID as `task.uUID`, following Flamenco's Go-to-JavaScript field mapping. Discovery requests use a short timeout and run outside Blender's UI thread. The official submission operator retains its own networking and packing behavior. Authorization errors are reported; credentials are not embedded in the Manager URL.

## Validation scope

See the [0.4.4 field report](VALIDATION_0.4.4.zh-CN.md) for the tested Windows configuration. Earlier reports cover [0.4.3](TESTING.md), [0.4.2](TESTING_0.4.2.md) and [0.4.0](TESTING_0.4.0.md).

Logical Workers on one Linux host can verify real Manager compilation, routing, and recovery behavior. They cannot establish a physical two-computer speedup, mixed-GPU compatibility, Windows/macOS filesystem behavior, or recovery from every network/storage/device failure. Source-level portability checks and actual platform runs are reported separately.

## References

- [Flamenco job types](https://flamenco.blender.org/usage/job-types/)
- [Jobs, tasks and commands](https://flamenco.blender.org/usage/jobs-tasks-commands/)
- [Manager configuration](https://flamenco.blender.org/usage/manager-configuration/)
- [Worker configuration](https://flamenco.blender.org/usage/worker-configuration/)
- [Official source and release tags](https://projects.blender.org/studio/flamenco/tags)
- [Official OpenAPI schema](https://projects.blender.org/studio/flamenco/src/branch/main/pkg/api/flamenco-openapi.yaml)

## Manager script refresh source

Flamenco 3.7 introduced on-demand job compiler loading; see [the official 3.9.3 change log](https://projects.blender.org/studio/flamenco/src/tag/v3.9.3/CHANGELOG.md) and [`compilerVMForJobType`](https://projects.blender.org/studio/flamenco/src/tag/v3.9.3/internal/manager/job_compilers/scripts.go). The Node Render UI therefore asks users to refresh after updating its component; a restart is conditional on an old version remaining visible. Version equality is still required before submission.
