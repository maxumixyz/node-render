# SPDX-License-Identifier: GPL-3.0-or-later

import json
import queue
import textwrap
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import bpy

from . import flamenco

MAX_FRAMES = 10000
_RESULT_TIMERS = set()
_MESSAGE_OWNER = object()


def _redraw(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()


def _message(layout, text, width=56):
    for line in textwrap.wrap(str(text), width=width) or [""]:
        layout.label(text=line)


def _preferences(context=None):
    context = context or bpy.context
    addon = context.preferences.addons.get(__package__)
    if addon is None:
        raise flamenco.IntegrationError("Enable Node Render in Blender Preferences first.")
    return addon.preferences


def _compatibility(scene):
    from .compat import inspect_scene

    return inspect_scene(scene)


def _selected(settings):
    return [node for node in settings.nodes if node.selected]


def _invalidate_estimates(self, context):
    scene = getattr(context, "scene", None)
    if scene is not None and hasattr(scene, "node_render"):
        scene.node_render.estimates_stale = True


def _mark_scene_stale(scene):
    if hasattr(scene, "node_render") and not scene.node_render.estimates_stale:
        scene.node_render.estimates_stale = True


def _settings_changed():
    for scene in getattr(bpy.data, "scenes", ()):
        _mark_scene_stale(scene)


@bpy.app.handlers.persistent
def _frame_changed(scene, *unused):
    _mark_scene_stale(scene)


@bpy.app.handlers.persistent
def _scene_changed(scene, depsgraph):
    if not hasattr(scene, "node_render") or scene.node_render.estimates_stale:
        return
    relevant = (bpy.types.Object, bpy.types.Mesh, bpy.types.Curve, bpy.types.Material,
                bpy.types.Light, bpy.types.Camera, bpy.types.World, bpy.types.NodeTree,
                bpy.types.Image, bpy.types.Collection)
    if any(isinstance(update.id, relevant) for update in depsgraph.updates):
        _mark_scene_stale(scene)


def _subscribe_scene_settings():
    if not hasattr(bpy.data, "scenes"):
        return False
    bpy.msgbus.clear_by_owner(_MESSAGE_OWNER)
    classes = {bpy.types.RenderSettings, bpy.types.ViewLayer, bpy.types.ColorManagedViewSettings,
               bpy.types.ColorManagedDisplaySettings, bpy.types.LayerCollection}
    for scene in bpy.data.scenes:
        classes.add(type(scene.cycles))
        for layer in scene.view_layers:
            classes.add(type(layer.cycles))
    for cls in classes:
        for prop in cls.bl_rna.properties:
            if prop.identifier == "rna_type" or prop.is_readonly:
                continue
            bpy.msgbus.subscribe_rna(key=(cls, prop.identifier), owner=_MESSAGE_OWNER,
                                    args=(), notify=_settings_changed)
    for name in ("camera", "world", "use_nodes"):
        bpy.msgbus.subscribe_rna(key=(bpy.types.Scene, name), owner=_MESSAGE_OWNER,
                                args=(), notify=_settings_changed)
    return True


def _deferred_subscribe():
    if not _subscribe_scene_settings():
        return 0.1
    return None


@bpy.app.handlers.persistent
def _file_loaded(*unused):
    if not _subscribe_scene_settings():
        bpy.app.timers.register(_deferred_subscribe, first_interval=0.1)
    _settings_changed()


def _project_key(scene):
    key = scene.get("node_render_project_key")
    if not key:
        key = uuid.uuid4().hex
        scene["node_render_project_key"] = key
    return str(key)


def _migrate_output(settings):
    if settings.configuration_version >= 4:
        return
    if settings.output_root and settings.output_root != "//renders/node-render/":
        try:
            settings.output_root = flamenco.normalize_shared_path(settings.output_root)
            settings.use_output_override = True
        except flamenco.IntegrationError:
            settings.output_root = ""
            settings.use_output_override = False
    else:
        settings.output_root = ""
        settings.use_output_override = False
    settings.configuration_version = 4
    if "refresh_learning" in settings:
        del settings["refresh_learning"]


def _output_path(settings, context=None):
    _migrate_output(settings)
    value = settings.output_root if settings.use_output_override else _preferences(context).shared_output_root
    if not value:
        raise flamenco.IntegrationError("Refresh Computers to use Manager storage, or choose a shared output folder.")
    return Path(flamenco.normalize_shared_path(value))


def _frames(scene, mode):
    if mode == "STILL":
        return [scene.frame_current]
    if scene.frame_end < scene.frame_start:
        raise flamenco.IntegrationError("The final frame must not be before the first frame.")
    count = (scene.frame_end - scene.frame_start) // max(1, scene.frame_step) + 1
    if count > MAX_FRAMES:
        raise flamenco.IntegrationError("Submit at most 10000 frames per job in this release.")
    return list(range(scene.frame_start, scene.frame_end + 1, max(1, scene.frame_step)))


def _frame_expression(frames):
    if len(frames) == 1:
        return str(frames[0])
    if frames[-1] - frames[0] + 1 == len(frames):
        return f"{frames[0]}-{frames[-1]}"
    return ",".join(str(frame) for frame in frames)


def _profile_text(cached):
    if not cached:
        return "Not yet confirmed by a Worker", ""
    profile = cached.get("profile", {})
    backend = str(profile.get("backend", "Unknown backend"))
    devices = [str(device.get("name", device.get("type", "Unknown device")))
               for device in (profile.get("devices") or []) if isinstance(device, dict)]
    hardware = backend + (" · " + ", ".join(devices) if devices else "")
    try:
        observed = datetime.fromtimestamp(float(cached["observed_at"]), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (KeyError, TypeError, ValueError, OverflowError):
        observed = "Time unavailable"
    return hardware, observed


def _update_estimates(scene):
    from .compat import scene_context
    from .core.learning import decide_plan, history_context, load_observations, read_generations

    settings = scene.node_render
    nodes = _selected(settings)
    for node in settings.nodes:
        node.estimate_text = ""
        node.estimate_reason = ""
        node.cached_hardware = "Select this computer to load its cached Worker confirmation"
        node.cached_observed = ""
    if not nodes:
        settings.estimates_stale = False
        return
    try:
        root = _output_path(settings)
        history = root / ".node-render" / "history"
        project = str(scene.get("node_render_project_key", "unassigned"))
        generations = read_generations(history, project, [node.worker_id for node in nodes])
        cooperative = (len(nodes) > 1 and _compatibility(scene)["supported"]
                       and (settings.mode == "STILL" or settings.cooperative_animation))
        regime = "cooperative" if cooperative else "whole-frame"
        base = scene_context(scene, project)
        registrations = []
        for node in nodes:
            cached = flamenco.cached_profile(root, node.worker_id)
            node.cached_hardware, node.cached_observed = _profile_text(cached)
            profile_key = cached["profile_key"] if cached else "unknown"
            context = history_context(base, project, node.worker_id, profile_key,
                                      generations[node.worker_id], regime)
            registrations.append({"context": context, "verified": False, "node_name": node.name})
        decision = decide_plan(load_observations(history), registrations, int(scene.cycles.samples))
        plan = {item["node_id"]: item for item in decision.get("allocation") or []}
        reasons = {item["node_id"]: item["message"] for item in decision.get("reasons", [])}
        for node in nodes:
            node.estimate_reason = reasons.get(node.worker_id, "Workers validate the current hardware and scene at job startup.")
            if not cooperative:
                node.estimate_text = "Frame queue"
            elif settings.mode == "ANIMATION" and scene.frame_current != scene.frame_start:
                node.estimate_text = "Per-frame plan"
                node.estimate_reason = "Each animation frame gets its own validated plan. This preview uses the current frame."
            elif decision["source"] == "calibration" or node.worker_id not in plan:
                node.estimate_text = "Learning"
            else:
                share = 100 * plan[node.worker_id]["length"] / scene.cycles.samples
                node.estimate_text = f"Estimate ~{share:.0f}%"
        settings.estimate_summary = "Cached estimate; Workers verify their current configuration before allocating work."
        settings.estimates_stale = False
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        for node in nodes:
            node.estimate_text = "Learning"
            node.estimate_reason = str(error)
        settings.estimate_summary = "No current estimate is available. Workers check the scene and hardware at startup."
        settings.estimates_stale = False


def _preflight(context):
    scene = context.scene
    settings = scene.node_render
    errors = []
    if bpy.app.version < (4, 4, 0):
        errors.append("Use Blender 4.4 or newer.")
    if scene.render.engine != "CYCLES":
        errors.append("Select Cycles as the render engine.")
    if not getattr(bpy.app, "online_access", True):
        errors.append("Enable Allow Online Access in Blender Preferences to contact Flamenco Manager.")
    if not bpy.data.filepath:
        errors.append("Save the project once before submitting; later jobs use separate snapshots.")
    editor = scene.sequence_editor
    strips = getattr(editor, "strips", getattr(editor, "sequences", ()))
    uses_sequence = scene.render.use_sequencer and any(not strip.mute for strip in strips)
    if scene.camera is None and not uses_sequence:
        errors.append("Select an active scene camera.")
    if getattr(scene.render, "is_movie_format", False):
        errors.append("Choose PNG or OpenEXR in Output Properties. Node Render produces an image sequence.")
    selected = _selected(settings)
    if not selected:
        errors.append("Refresh Computers and select at least one awake computer.")
    elif len(selected) > 32:
        errors.append("Select at most 32 computers.")
    for node in selected:
        if node.status != "awake" or not node.can_render:
            errors.append(f"{node.name} is not ready for Blender tasks.")
    try:
        url = flamenco.manager_url(context)
        flamenco.validate_worker_url(url, len(selected))
        _output_path(settings, context)
        _frames(scene, settings.mode)
    except (flamenco.IntegrationError, OSError, ValueError) as error:
        errors.append(str(error))
    return errors


def _refresh_result(scene):
    settings = scene.node_render
    if not settings.last_submission_token or not settings.last_submission_root:
        return False
    try:
        receipt = flamenco.read_submission(settings.last_submission_root, settings.last_submission_token)
    except FileNotFoundError:
        settings.result_status = "Waiting for the first Worker to confirm the output path."
        return False
    except (OSError, ValueError, flamenco.IntegrationError) as error:
        settings.result_status = "Cannot read the local result receipt: " + str(error)
        return False
    settings.actual_output_path = str(receipt["output"])
    settings.actual_report_path = str(receipt["report"])
    settings.actual_job_id = receipt["job_id"]
    settings.result_status = receipt["status"].replace("_", " ").title()
    return receipt["status"] in {"completed", "failed", "canceled"}


def _watch_result(scene, token, url):
    began = time.monotonic()
    replies = queue.SimpleQueue()
    next_query = began
    pending = False

    def read_failure(job_id):
        try:
            message = flamenco.ManagerClient(url, timeout=2).job_failure(job_id, token)
        except (ValueError, flamenco.IntegrationError):
            message = None
        replies.put(message)

    def poll():
        nonlocal pending, next_query
        try:
            if not hasattr(scene, "node_render") or scene.node_render.last_submission_token != token:
                _RESULT_TIMERS.discard(poll)
                return None
            finished = _refresh_result(scene)
            settings = scene.node_render
            if pending and not replies.empty():
                message = replies.get()
                pending = False
                if message and not finished:
                    settings.result_status = message
                    finished = True
            now = time.monotonic()
            if (not finished and not pending and settings.actual_job_id and now >= next_query
                    and getattr(bpy.app, "online_access", True)):
                pending = True
                next_query = now + 20
                threading.Thread(target=read_failure, args=(settings.actual_job_id,), daemon=True).start()
            _redraw(bpy.context)
            if finished or time.monotonic() - began > 3600:
                _RESULT_TIMERS.discard(poll)
                return None
            return 3.0 if time.monotonic() - began < 60 else 10.0
        except ReferenceError:
            _RESULT_TIMERS.discard(poll)
            return None

    _RESULT_TIMERS.add(poll)
    bpy.app.timers.register(poll, first_interval=1.0)


class NodeRenderPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    shared_output_root: bpy.props.StringProperty(
        name="Shared Output Default", subtype="DIR_PATH", default="",
        description="Absolute shared folder inherited by new projects; saved with Blender Preferences",
        update=_invalidate_estimates,
    )
    default_manager: bpy.props.StringProperty(default="")

    def draw(self, context):
        self.layout.prop(self, "shared_output_root")
        _message(self.layout, "New projects use this shared folder. Refresh Computers can initialize it from Manager storage.")


class NodeRenderComputer(bpy.types.PropertyGroup):
    worker_id: bpy.props.StringProperty()
    name: bpy.props.StringProperty()
    status: bpy.props.StringProperty()
    platform: bpy.props.StringProperty()
    can_render: bpy.props.BoolProperty(default=False)
    selected: bpy.props.BoolProperty(name="Use", default=False, update=_invalidate_estimates)
    estimate_text: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    estimate_reason: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    cached_hardware: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    cached_observed: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})


class NodeRenderSettings(bpy.types.PropertyGroup):
    configuration_version: bpy.props.IntProperty(default=0, options={"HIDDEN"})
    job_name: bpy.props.StringProperty(name="Job Name", default="")
    mode: bpy.props.EnumProperty(
        name="Render", items=[
            ("STILL", "Current Frame", "Share the current frame across selected computers when the scene supports it"),
            ("ANIMATION", "Animation", "Render the scene's frame range as an image sequence"),
        ], default="STILL", update=_invalidate_estimates,
    )
    use_output_override: bpy.props.BoolProperty(
        name="Override for This Project", default=False, update=_invalidate_estimates,
    )
    output_root: bpy.props.StringProperty(
        name="Project Output", subtype="DIR_PATH", default="",
        description="Absolute shared output folder for this project only", update=_invalidate_estimates,
    )
    nodes: bpy.props.CollectionProperty(type=NodeRenderComputer)
    nodes_index: bpy.props.IntProperty()
    refreshing: bpy.props.BoolProperty(default=False, options={"SKIP_SAVE"})
    status_message: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    discovered_manager: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    manager_storage: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    estimates_stale: bpy.props.BoolProperty(default=True, options={"SKIP_SAVE"})
    estimate_summary: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})
    expert: bpy.props.BoolProperty(name="Advanced", default=False)
    cooperative_animation: bpy.props.BoolProperty(
        name="Share Each Frame", default=False,
        description="Share samples on each compatible animation frame; automatic mode uses a persistent frame queue",
        update=_invalidate_estimates,
    )
    last_submission_token: bpy.props.StringProperty(default="", options={"HIDDEN"})
    last_submission_root: bpy.props.StringProperty(default="", options={"HIDDEN"})
    last_snapshot: bpy.props.StringProperty(default="", options={"HIDDEN"})
    actual_output_path: bpy.props.StringProperty(default="", options={"HIDDEN"})
    actual_report_path: bpy.props.StringProperty(default="", options={"HIDDEN"})
    actual_job_id: bpy.props.StringProperty(default="", options={"HIDDEN"})
    result_status: bpy.props.StringProperty(default="", options={"SKIP_SAVE"})


class NODE_RENDER_UL_computers(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_property, index):
        row = layout.row(align=True)
        check = row.row(align=True)
        check.enabled = item.status == "awake" and item.can_render
        check.prop(item, "selected", text="")
        row.label(text=item.name, icon="DESKTOP")
        if item.selected and item.estimate_text and not data.estimates_stale:
            row.label(text=item.estimate_text)
        row.label(text=item.status.replace("-", " ").title())


class NODE_RENDER_OT_refresh(bpy.types.Operator):
    bl_idname = "node_render.refresh"
    bl_label = "Refresh Computers"
    bl_description = "Find Flamenco computers, Manager storage, and cached performance information"
    _timer = None
    _queue = None
    _scene = None

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not context.scene.node_render.refreshing

    def execute(self, context):
        if not getattr(bpy.app, "online_access", True):
            self.report({"ERROR"}, "Enable Allow Online Access in Blender Preferences to contact Flamenco Manager.")
            return {"CANCELLED"}
        try:
            url = flamenco.manager_url(context)
        except flamenco.IntegrationError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        settings = context.scene.node_render
        settings.refreshing = True
        settings.status_message = "Finding computers…"
        self._scene = context.scene
        self._queue = queue.Queue()
        self._url = url
        result_queue = self._queue

        def read_manager():
            try:
                result_queue.put((True, flamenco.ManagerClient(url).discover()))
            except Exception as error:
                result_queue.put((False, str(error)))

        threading.Thread(target=read_manager, daemon=True).start()
        self._timer = context.window_manager.event_timer_add(0.15, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        try:
            valid = self._scene and hasattr(self._scene, "node_render")
        except ReferenceError:
            valid = False
        if not valid:
            self._scene = None
            self._finish(context)
            return {"CANCELLED"}
        if event.type == "ESC":
            self.cancel(context)
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        try:
            success, result = self._queue.get_nowait()
        except queue.Empty:
            return {"RUNNING_MODAL"}
        settings = self._scene.node_render
        if success:
            previous = {node.worker_id: node.selected for node in settings.nodes}
            same_manager = settings.discovered_manager == self._url
            settings.nodes.clear()
            for worker in result["workers"]:
                item = settings.nodes.add()
                item.worker_id = worker["id"]
                item.name = worker.get("name", worker["id"])
                item.status = worker.get("status", "unknown")
                item.platform = worker.get("platform", "")
                item.can_render = "blender" in worker.get("supported_task_types", [])
                ready = item.status == "awake" and item.can_render
                item.selected = ready and (previous.get(item.worker_id, True) if same_manager else True)
            settings.discovered_manager = self._url
            settings.manager_storage = result["storage"]["location"]
            preferences = _preferences(context)
            _migrate_output(settings)
            ready = sum(node.status == "awake" and node.can_render for node in settings.nodes)
            settings.status_message = f"{ready} ready / {len(settings.nodes)} registered computers"
            if not preferences.shared_output_root:
                try:
                    preferences.shared_output_root = flamenco.suggested_output_root(settings.manager_storage)
                    preferences.default_manager = self._url
                except flamenco.IntegrationError as error:
                    settings.status_message += "; " + str(error)
            _update_estimates(self._scene)
            try:
                flamenco.refresh_official(context)
            except flamenco.IntegrationError as error:
                settings.status_message += "; " + str(error)
        else:
            settings.status_message = result
            self.report({"ERROR"}, result)
        self._finish(context)
        return {"FINISHED" if success else "CANCELLED"}

    def _finish(self, context):
        if self._timer:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        if self._scene and hasattr(self._scene, "node_render"):
            self._scene.node_render.refreshing = False
        _redraw(context)

    def cancel(self, context):
        if self._scene and hasattr(self._scene, "node_render"):
            self._scene.node_render.status_message = "Refresh canceled"
        self._finish(context)


class NODE_RENDER_OT_manager_output(bpy.types.Operator):
    bl_idname = "node_render.manager_output"
    bl_label = "Use Manager Storage"
    bl_description = "Set the shared default to the storage location reported for this computer by Manager"

    def execute(self, context):
        settings = context.scene.node_render
        if not settings.manager_storage:
            self.report({"ERROR"}, "Refresh Computers first.")
            return {"CANCELLED"}
        try:
            preferences = _preferences(context)
            preferences.shared_output_root = flamenco.suggested_output_root(settings.manager_storage)
            preferences.default_manager = settings.discovered_manager
            settings.use_output_override = False
        except flamenco.IntegrationError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class NODE_RENDER_OT_reset_performance(bpy.types.Operator):
    bl_idname = "node_render.reset_performance"
    bl_label = "Reset Performance"
    bl_description = "Relearn this project's selected computers next time; keep rendered images, other projects, and running tasks"

    def execute(self, context):
        from .core.learning import reset_performance

        settings = context.scene.node_render
        nodes = _selected(settings)
        if not nodes:
            self.report({"ERROR"}, "Select the computers whose performance should be reset.")
            return {"CANCELLED"}
        try:
            history = _output_path(settings, context) / ".node-render" / "history"
            reset_performance(history, _project_key(context.scene), [node.worker_id for node in nodes])
            _update_estimates(context.scene)
            for node in nodes:
                node.estimate_text = "Learning"
        except (OSError, ValueError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        settings.status_message = f"Reset this project's {len(nodes)} selected computers. The next AUTO job learns again."
        self.report({"INFO"}, settings.status_message)
        return {"FINISHED"}


class NODE_RENDER_OT_install(bpy.types.Operator):
    bl_idname = "node_render.install_manager"
    bl_label = "Install Manager Component"
    bl_description = "Select the Flamenco Manager folder to install or update this job type"
    directory: bpy.props.StringProperty(subtype="DIR_PATH")
    filter_folder: bpy.props.BoolProperty(default=True, options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        try:
            flamenco.install_manager_script(self.directory, Path(__file__).parent)
        except (flamenco.IntegrationError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        context.scene.node_render.status_message = "Manager component installed. Refresh Computers to load it; restart Manager only if the old version remains."
        self.report({"INFO"}, "Installed. Refresh Computers; restart Manager only if needed.")
        return {"FINISHED"}


class NODE_RENDER_OT_check(bpy.types.Operator):
    bl_idname = "node_render.check"
    bl_label = "Check Setup"
    bl_description = "Check this computer's scene, Manager component, and shared-folder read/write access"

    def execute(self, context):
        errors = _preflight(context)
        settings = context.scene.node_render
        if errors:
            settings.status_message = errors[0]
            self.report({"ERROR"}, " | ".join(errors))
            return {"CANCELLED"}
        try:
            flamenco.ManagerClient(flamenco.manager_url(context)).require_job_type()
            flamenco.check_local_output(_output_path(settings, context))
            _update_estimates(context.scene)
        except (OSError, flamenco.IntegrationError) as error:
            settings.status_message = str(error)
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        settings.status_message = "Local checks passed. Remote file access and actual devices are checked when Workers start."
        self.report({"INFO"}, settings.status_message)
        return {"FINISHED"}


class NODE_RENDER_OT_result(bpy.types.Operator):
    bl_idname = "node_render.result"
    bl_label = "Job Result"
    action: bpy.props.EnumProperty(items=[("REFRESH", "Refresh", "Refresh result paths"), ("OPEN", "Open", "Open rendered images"), ("COPY", "Copy", "Copy actual output path"), ("REPORT", "Report", "Open the latest job report")])

    def execute(self, context):
        settings = context.scene.node_render
        if self.action == "REFRESH" or not settings.actual_output_path:
            finished = _refresh_result(context.scene)
            if not finished and settings.actual_job_id and getattr(bpy.app, "online_access", True):
                try:
                    client = flamenco.ManagerClient(flamenco.manager_url(context), timeout=2)
                    failure = client.job_failure(settings.actual_job_id, settings.last_submission_token)
                    if failure:
                        settings.result_status = failure
                except (ValueError, flamenco.IntegrationError):
                    pass
        if self.action == "REFRESH":
            return {"FINISHED"}
        value = settings.actual_report_path if self.action == "REPORT" else settings.actual_output_path
        if not value:
            self.report({"INFO"}, "The output path appears after the first Worker confirms it.")
            return {"CANCELLED"}
        if self.action == "COPY":
            context.window_manager.clipboard = value
            self.report({"INFO"}, "Output path copied.")
            return {"FINISHED"}
        if not Path(value).exists():
            self.report({"INFO"}, "The report or output folder is not available on this computer yet.")
            return {"CANCELLED"}
        bpy.ops.wm.path_open(filepath=value)
        return {"FINISHED"}


class NODE_RENDER_OT_submit(bpy.types.Operator):
    bl_idname = "node_render.submit"
    bl_label = "Submit Render"
    bl_description = "Create a separate project snapshot, package with Flamenco, and render on selected computers"

    @classmethod
    def poll(cls, context):
        if context.scene is None or context.scene.node_render.refreshing:
            return False
        return getattr(context.window_manager, "flamenco_bat_status", "IDLE") in {"IDLE", "DONE", "ABORTED"}

    def execute(self, context):
        from .core.learning import read_generations

        settings = context.scene.node_render
        errors = _preflight(context)
        if errors:
            settings.status_message = errors[0]
            self.report({"ERROR"}, errors[0])
            return {"CANCELLED"}
        try:
            url = flamenco.manager_url(context)
            if settings.discovered_manager != url:
                raise flamenco.IntegrationError("The Manager connection changed. Refresh Computers before submitting.")
            client = flamenco.ManagerClient(url)
            client.require_job_type()
            selected_ids = [node.worker_id for node in _selected(settings)]
            output_root = _output_path(settings, context)
            flamenco.check_local_output(output_root)
            runtime = flamenco.deploy_runtime(output_root, Path(__file__).parent)
            tag_id, workers = client.ensure_selection_tag(selected_ids)
            frames = _frames(context.scene, settings.mode)
            project_key = _project_key(context.scene)
            _update_estimates(context.scene)
            generations = read_generations(output_root / ".node-render" / "history", project_key, selected_ids)
            name = settings.job_name.strip() or Path(bpy.data.filepath).stem
            if any(ord(character) < 32 for character in name):
                raise flamenco.IntegrationError("The job name contains a control character.")
            identity = flamenco.submission_identity(name)
            nodes = [{"id": worker["id"], "name": worker.get("name", worker["id"]),
                      "platform": worker.get("platform", "")} for worker in workers]
            values = dict(identity,
                runtime_version=flamenco.VERSION, job_name=name,
                mode="SAMPLES" if settings.mode == "ANIMATION" and settings.cooperative_animation else settings.mode,
                frames=_frame_expression(frames), total_samples=int(context.scene.cycles.samples),
                nodes_json=json.dumps(nodes, ensure_ascii=True, separators=(",", ":")),
                generations_json=json.dumps(generations, separators=(",", ":")),
                manager_url=url, render_output_root=output_root.as_posix(), runtime_path=runtime.as_posix(),
                project_key=project_key, learning_mode="AUTO", scene=context.scene.name,
                cooperative_allowed=bool(_compatibility(context.scene)["supported"]),
            )
            flamenco.configure_submission(context, values, tag_id)
        except (flamenco.IntegrationError, OSError, ValueError, RuntimeError) as error:
            settings.status_message = str(error)
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        settings.last_submission_token = identity["submission_token"]
        settings.last_submission_root = str(output_root)
        settings.actual_output_path = ""
        settings.actual_report_path = ""
        settings.actual_job_id = ""
        settings.result_status = "Waiting for Worker verification."
        _watch_result(context.scene, identity["submission_token"], url)
        if getattr(context.window_manager, "flamenco_bat_status", "") == "DONE":
            settings.status_message = "Snapshot submitted. View Jobs for remote checks and progress."
        else:
            settings.status_message = "Flamenco is preparing the snapshot and assets. Remote checks begin when Workers start."
        return {"FINISHED"}


class NODE_RENDER_PT_main(bpy.types.Panel):
    bl_label = "Node Render"
    bl_idname = "NODE_RENDER_PT_main"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "render"

    def draw(self, context):
        layout = self.layout
        settings = context.scene.node_render
        try:
            url = flamenco.manager_url(context)
            preferences = _preferences(context)
        except flamenco.IntegrationError as error:
            _message(layout.box(), str(error))
            _message(layout, "Install the official Flamenco add-on from your Manager's home page.")
            return
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(settings, "job_name")
        layout.prop(settings, "mode")
        if settings.mode == "ANIMATION":
            row = layout.row(align=True)
            row.prop(context.scene, "frame_start", text="First")
            row.prop(context.scene, "frame_end", text="Last")
            layout.prop(context.scene, "frame_step", text="Step")
        else:
            layout.label(text=f"Frame {context.scene.frame_current} · scene render settings", icon="IMAGE_DATA")
        box = layout.box()
        row = box.row(align=True)
        row.label(text="Computers")
        refresh = row.row(align=True)
        refresh.enabled = not settings.refreshing
        refresh.operator("node_render.refresh", text="Refresh", icon="FILE_REFRESH")
        if settings.nodes:
            box.template_list("NODE_RENDER_UL_computers", "", settings, "nodes", settings, "nodes_index", rows=min(6, max(2, len(settings.nodes))))
        else:
            box.label(text="Refresh to find connected computers.")
        box.label(text=f"{len(_selected(settings))} selected · automatic workload")
        if settings.estimate_summary and not settings.estimates_stale:
            _message(box, settings.estimate_summary)
        elif settings.nodes and settings.estimates_stale:
            _message(box, "Check Setup to refresh estimates for the current scene.")
        if settings.use_output_override:
            layout.prop(settings, "output_root", text="Shared Output")
        else:
            layout.prop(preferences, "shared_output_root", text="Shared Output Default")
        layout.prop(settings, "use_output_override")
        compatibility = _compatibility(context.scene)
        if not compatibility["supported"]:
            fallback = layout.box()
            fallback.label(text="Automatic full-frame rendering", icon="INFO")
            for reason in compatibility["reasons"][:3]:
                _message(fallback, reason)
        row = layout.row(align=True)
        row.operator("node_render.check", text="Check Setup", icon="CHECKMARK")
        row.operator("node_render.submit", text="Submit Render", icon="RENDER_STILL")
        layout.operator("wm.url_open", text="View Jobs", icon="URL").url = url + "/"
        if settings.status_message:
            _message(layout, settings.status_message)
        progress = getattr(context.window_manager, "flamenco_bat_status", "IDLE")
        if progress not in {"IDLE", "DONE", "ABORTED"}:
            _message(layout, getattr(context.window_manager, "flamenco_bat_status_txt", progress))
        if settings.last_submission_token:
            result = layout.box()
            row = result.row(align=True)
            row.label(text="Latest Submission")
            row.operator("node_render.result", text="", icon="FILE_REFRESH").action = "REFRESH"
            _message(result, settings.result_status)
            if settings.actual_output_path:
                _message(result, settings.actual_output_path)
            row = result.row(align=True)
            row.enabled = bool(settings.actual_output_path)
            row.operator("node_render.result", text="Open Output", icon="FILE_FOLDER").action = "OPEN"
            row.operator("node_render.result", text="Copy Path", icon="COPYDOWN").action = "COPY"
            result.operator("node_render.result", text="Open Report", icon="TEXT").action = "REPORT"
        layout.prop(settings, "expert", icon="TRIA_DOWN" if settings.expert else "TRIA_RIGHT", emboss=False)
        if settings.expert:
            advanced = layout.box()
            if settings.mode == "ANIMATION":
                advanced.prop(settings, "cooperative_animation")
            advanced.operator("node_render.reset_performance", icon="FILE_REFRESH")
            _message(advanced, "Reset affects this project and the checked computers. Existing results and running jobs remain intact.")
            if settings.nodes:
                node = settings.nodes[min(settings.nodes_index, len(settings.nodes) - 1)]
                advanced.separator()
                advanced.label(text=node.name + " · last Worker confirmation")
                _message(advanced, node.cached_hardware or "Not yet confirmed")
                if node.cached_observed:
                    advanced.label(text=node.cached_observed)
                _message(advanced, "Cached information; the next job verifies actual enabled devices again.")
                if node.estimate_reason:
                    _message(advanced, node.estimate_reason)
            advanced.separator()
            advanced.operator("node_render.manager_output", icon="FILE_FOLDER")
            _message(advanced, "The shared default is stored in Blender Preferences. Use Save Preferences if automatic saving is disabled.")
            _message(advanced, "Each job saves a unique snapshot beside the project and uses Flamenco's asset transfer. Original files and backup settings stay unchanged.")
            advanced.label(text="Manager: " + url)
            advanced.operator("node_render.install_manager", icon="IMPORT")


CLASSES = (
    NodeRenderPreferences, NodeRenderComputer, NodeRenderSettings, NODE_RENDER_UL_computers,
    NODE_RENDER_OT_refresh, NODE_RENDER_OT_manager_output, NODE_RENDER_OT_reset_performance,
    NODE_RENDER_OT_install, NODE_RENDER_OT_check, NODE_RENDER_OT_result,
    NODE_RENDER_OT_submit, NODE_RENDER_PT_main,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.node_render = bpy.props.PointerProperty(type=NodeRenderSettings)
    if not _subscribe_scene_settings():
        bpy.app.timers.register(_deferred_subscribe, first_interval=0.1)
    bpy.app.handlers.load_post.append(_file_loaded)
    bpy.app.handlers.frame_change_post.append(_frame_changed)
    bpy.app.handlers.depsgraph_update_post.append(_scene_changed)


def unregister():
    bpy.msgbus.clear_by_owner(_MESSAGE_OWNER)
    if bpy.app.timers.is_registered(_deferred_subscribe):
        bpy.app.timers.unregister(_deferred_subscribe)
    for handlers, callback in ((bpy.app.handlers.load_post, _file_loaded),
                               (bpy.app.handlers.frame_change_post, _frame_changed),
                               (bpy.app.handlers.depsgraph_update_post, _scene_changed)):
        if callback in handlers:
            handlers.remove(callback)
    for callback in tuple(_RESULT_TIMERS):
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)
    _RESULT_TIMERS.clear()
    flamenco.release_snapshot_operator()
    if hasattr(bpy.types.Scene, "node_render"):
        del bpy.types.Scene.node_render
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
