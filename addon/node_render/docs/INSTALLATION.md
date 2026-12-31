# Installation and daily use

## Prerequisites

Enable **Allow Online Access** in Blender Preferences on the submitting computer. Use a working Flamenco Manager and its official Blender add-on. Each selected computer needs a running Worker accepting the normal `blender` task type and a compatible Blender executable. Cooperative rendering targets Blender 4.4.x; 4.4.3 is the primary tested build. Use the same build on cooperating machines.

Each computer must be able to read the submitted scene/assets and read/write the shared output root. A folder that exists only on the submitting computer is insufficient. For Windows drive letters, UNC paths, or mixed operating systems, configure the existing Flamenco path-variable mappings.

## Install or upgrade

1. Finish existing jobs first. Pending jobs and retries keep their original runtime. Submit a new job after the upgrade to use the logging fix.
2. In Blender **Preferences → Add-ons → Install from Disk**, choose `node_render-0.4.5.zip`, then enable Node Render. The large release ZIP contains source and documentation; install the smaller ZIP inside `install/`.
3. Keep the official Flamenco add-on enabled and configure a Manager hostname/address reachable from every Worker. In a multi-computer farm, `localhost` on a Worker points to itself.
4. On the Manager computer, open **Render Properties → Node Render → Advanced → Install Manager Component**, and choose the folder containing `flamenco-manager` or `flamenco-manager.exe`. The installer adds/updates its own script and backs up a different previous copy.
5. Click **Computers → Refresh** to load the updated job compiler. Flamenco 3.7 and later reload scripts on demand; restart Manager only if it still reports the old component. The extension, compiler and Worker runtime must all identify 0.4.5. Node Render checks this before dispatch.
6. Select the awake computers to use.
7. Set **Shared Output Default**. It can be initialized from Manager storage. The value is stored in Blender Preferences; save preferences if automatic saving is disabled. New projects inherit it. **Override for This Project** provides a separate explicit root.
8. Use **Check Setup**, then **Submit Render**.

Existing users keep their configured shared output folder and project locations. For example, `Z:/NodeRender/` and `Z:/Project/` work when that drive maps to the shared storage on every computer; paths and machine identities are not hard-coded. This update does not require Reset Performance, new Worker configuration or device changes. See [the 0.4.5 upgrade guide](UPGRADE_0.4.5.zh-CN.md).

If Manager lives on another machine whose executable folder is not available through the file browser, copy the included `scripts/node_render.js` there using the file manager, then refresh. If the old job type remains visible, restart Manager. Node Render does not remotely administer the machine.

## Hardware configuration

On each node, open the same Blender version under the same user account as the Worker. Select the desired backend and checked devices in **Preferences → System → Cycles Render Devices**, and save preferences. The scene's CPU/GPU Compute setting also applies.

Node Render reads that saved configuration. It does not enable an unchecked CPU or switch CUDA/OptiX/oneAPI/HIP/Metal automatically. Device reporting filters to the active backend; unused device entries from another backend do not invalidate history. The panel shows the last Worker-confirmed configuration and timestamp, not live hardware utilization. A new job verifies it again.

## Normal submission

Save a new project once, then choose **Current Frame** or **Animation**. Set the desired scene samples, resolution, passes, compositor, and output format in Blender. Node Render shows when those settings require native full-frame rendering.

Click **Submit Render**. A unique `.blend` snapshot is saved beside the original project, and the official Flamenco operator handles asset packaging/submission. The working file is not replaced and its backup settings are not changed. Existing relative assets retain their relationship through the snapshot/official packaging workflow. A project directory without write permission produces an explicit Save As instruction; the tool does not delete backup files or disable backups.

The Manager/Workers continue to run as usual. Node Render adds no manual role strings, per-device launchers, or PowerShell setup to normal rendering.

## Local files and reliable publication

Node Render saves its own render intermediates and final images to a Worker-local cache, validates them, and publishes them to the same configured shared output root. There is no extra path setting to configure. Workers need sufficient free local disk space as well as shared storage.

Copying uses a unique temporary destination, read-back SHA-256 validation and replacement only after a complete transfer. Transient copy/rename failures have bounded retries. A valid local result retained after an exhausted transfer can be reused if the same task is retried on the same Worker; a different Worker can use only valid shared checkpoints. Already-running tasks keep their original runtime and cannot be upgraded in place.

User-authored compositor File Output nodes keep their existing paths and native behavior. Their additional files are not covered by Node Render's managed-file publication checks.

## Results

**View Jobs** opens Manager. **Latest Submission** receives the actual output receipt from the Worker and offers **Open Output**, **Copy Path**, and **Open Report**. Readable output folders include the project name, UTC submission timestamp, and short identifiers; the full job UUID remains in metadata.

Navigation resolves the receipt's relative path against the submitter's shared root, so a Worker's native mount path is not assumed to work on another operating system. Saved paths are not guessed from a pasted merge log.

Reports separate cached planning, the frozen runtime plan, actual sample ranges, original producers of recovered intervals, measured phases, and native fallback. Timings from different machine clocks are not presented as a verified end-to-end benchmark.

## Reset and migration

**Advanced → Reset Performance** acts once on the current project and selected computers. It changes their learning generation and immediately marks estimates for learning. It does not delete rendered files, other projects' history, or active job data. Already-running jobs may finish, but their old-generation timing cannot repopulate the reset context.

Old 0.3.x timing records are retained for audit and not treated as equivalent to the new Cycles phase measurements. Expect an initial 0.4 learning run; unchanged subsequent workloads should use History. If a scene or device changes, the report explains why a new measurement was needed.

## Preflight and errors

Local setup checks confirm Manager/job type, selected Worker availability, and submitter access to the output root. Worker startup then verifies its runtime and output read/write/rename access, plus external libraries and used FILE image paths. Missing external library and image paths are advisory warnings, recorded in the Worker log and per-task preflight JSON; rendering continues under Blender's native behavior. Other dependency types, such as caches, image sequences, and UDIMs, still rely on Blender and Flamenco's resource handling. This is not a claim that the submitter remotely inspected every asset on every computer.

The default readiness timeout is 90 seconds; it is an internal bounded coordination policy, not a normal UI tuning control. At the deadline, only verified nodes receive work. Inaccessible shared storage must be repaired. Missing external assets can affect the final image and should be repaired if needed.
