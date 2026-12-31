"""Flamenco runtime for whole-computer rendering and sample cooperation."""

from pathlib import Path
from contextlib import nullcontext
import argparse
import json
import os
import platform
import re
import shutil
import socket
import sys
import time
import urllib.parse
import urllib.request
import uuid

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from core.learning import (append_observation, build_plan, decide_plan, history_context,
                           load_observations, model_from_observation, with_regime)
from compat import inspect_scene, scene_context
import exr
import exr_zip
import image_io
import storage
from postprocess import composite, denoise_settings
from state import (atomic_json, checkpoint_ticket, claim_slot, commit_ticket, committed_receipts,
                   digest_file, digest_json, read_json,
                   shared_lock, transaction)
from reporting import refresh_job_report, write_report, write_submission

VERSION = "0.4.4"


def assigned_worker(manager_url, task_id):
    parsed = urllib.parse.urlsplit(manager_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise ValueError("Manager URL must be an HTTP(S) address without embedded credentials")
    url = manager_url.rstrip("/") + "/api/v3/tasks/" + urllib.parse.quote(task_id, safe="")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        task = json.load(response)
    worker = task.get("worker") or {}
    if not worker.get("id"):
        raise RuntimeError("Manager did not identify the worker assigned to this task")
    return {"id": worker["id"], "name": worker.get("name", worker["id"])}


def hardware_profile(scene):
    import bpy
    profile = {"system": platform.system(), "machine": platform.machine(),
               "cpu": platform.processor(), "logical_cpus": os.cpu_count(),
               "blender": list(bpy.app.version), "build": bpy.app.build_hash.decode(),
               "device": scene.cycles.device, "threads_mode": scene.render.threads_mode,
               "threads": scene.render.threads, "backend": "CPU", "devices": []}
    if scene.cycles.device == "GPU":
        preferences = bpy.context.preferences.addons.get("cycles")
        if preferences is None:
            raise RuntimeError("Cycles GPU preferences are unavailable on this worker")
        preferences = preferences.preferences
        preferences.refresh_devices()
        profile["backend"] = preferences.compute_device_type
        active_devices = preferences.get_devices_for_type(preferences.compute_device_type)
        profile["devices"] = sorted(
            ({"id": device.id, "name": device.name, "type": device.type}
             for device in active_devices if device.use), key=lambda d: d["id"])
        if not any(device["type"] != "CPU" for device in profile["devices"]):
            raise RuntimeError("GPU rendering was requested but no GPU is enabled on this worker")
    else:
        profile["devices"] = [{"id": "CPU", "name": profile["cpu"] or "CPU", "type": "CPU"}]
    return profile, digest_json(profile)


def _context(scene, cfg, identity, regime="cooperative"):
    base = scene_context(scene, cfg["project_key"])
    profile, profile_key = hardware_profile(scene)
    generation = cfg.get("history_generations", {}).get(identity["id"], 0)
    context = history_context(base, cfg["project_key"], identity["id"], profile_key, generation, regime)
    return context, profile


def _metadata_root():
    return HERE.parents[1]


def _remember_profile(cfg, context, profile, identity):
    path = _metadata_root() / "profiles" / (identity["id"] + ".json")
    atomic_json(path, {"schema": 2, "node_id": identity["id"], "node_name": identity["name"],
                      "profile": profile, "profile_key": context["profile_key"], "context": context,
                      "observed_at": time.time(), "job_id": cfg["job_id"], "version": VERSION})
    print("NODE RENDER DEVICES:", profile["backend"],
          ", ".join(device["name"] for device in profile["devices"]), flush=True)


def _render_key(scene, context):
    import bpy
    return digest_json({"scene": context["scene_key"], "settings": context["settings_key"],
                        "frame": scene.frame_current, "features": context["features"],
                        "seed": scene.cycles.seed, "animated_seed": scene.cycles.use_animated_seed,
                        "samples": scene.cycles.samples,
                        "subset": [getattr(scene.cycles, key, None) for key in
                                   ("use_sample_subset", "sample_offset", "sample_subset_length")],
                        "output_format": scene.render.image_settings.file_format,
                        "color_management": [getattr(scene.view_settings, key, None) for key in
                                             ("view_transform", "look", "exposure", "gamma", "use_curve_mapping")],
                        "version": list(bpy.app.version),
                        "build": bpy.app.build_hash.decode(), "layers": [
                            layer.name for layer in scene.view_layers if layer.use]})


def _learn(directory, observation):
    try:
        append_observation(directory, observation)
    except (OSError, ValueError) as error:
        print("NODE RENDER: image saved; timing history could not be updated:", error, flush=True)


def _observation(context, cfg, identity, phase, samples, seconds, event, overhead=None):
    value = dict(context, event_id=event, job_id=cfg["job_id"],
                 timestamp=time.time(), samples=samples, render_seconds=seconds,
                 phase=phase, node_name=identity["name"], tool_version=VERSION)
    if overhead is not None:
        value["overhead_seconds"] = overhead
    return value


def _whole_timing_is_exact(scene):
    cycles = scene.cycles
    if cycles.use_adaptive_sampling or cycles.time_limit or cycles.use_sample_subset:
        return False
    if cycles.use_layer_samples != "IGNORE":
        if any(layer.use and layer.samples > 0 for layer in scene.view_layers):
            return False
    return True


def _prepare_samples(scene, total, denoise):
    render, cycles = scene.render, scene.cycles
    render.use_compositing = False
    render.use_sequencer = False
    render.use_stamp = False
    render.use_file_extension = True
    render.use_overwrite = True
    render.use_placeholder = False
    render.use_persistent_data = True
    render.image_settings.file_format = "OPEN_EXR_MULTILAYER"
    render.image_settings.color_depth = "32"
    render.image_settings.exr_codec = "ZIP"
    cycles.samples = total
    cycles.use_sample_subset = True
    cycles.use_adaptive_sampling = False
    cycles.use_denoising = False
    cycles.time_limit = 0
    for layer in scene.view_layers:
        if layer.use:
            layer.cycles.pass_debug_sample_count = False
            if denoise[layer.name]["enabled"]:
                layer.cycles.denoising_store_passes = True
    exr.prepare_sample_passes(scene)


def _cache_scope(cfg, identity, task_id, context, render_key, kind):
    return {"version": VERSION, "kind": kind, "job_id": cfg["job_id"],
            "frame": cfg["frame"], "task_id": task_id, "node_id": identity["id"],
            "profile_key": context.get("profile_key"), "render_key": render_key,
            "config_hash": digest_json({key: value for key, value in cfg.items() if not key.startswith("_")})}


def _clear_local_result(scope):
    try:
        directory = storage.local_directory(scope)
        with shared_lock(directory / "render.lock"):
            for path in directory.iterdir():
                if path.name == "render.lock":
                    continue
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
    except (OSError, storage.StorageError) as error:
        print("NODE RENDER: published result is safe; local cache cleanup will wait: " + str(error), flush=True)


def _cached_record(directory, scope, names):
    manifest = directory / "result.json"
    if not manifest.exists():
        return None
    try:
        value = read_json(manifest)
        if value.get("scope") != scope:
            raise ValueError("Local result belongs to another render configuration")
        files = names(value)
        if not files:
            raise ValueError("Local result has no files")
        for name, checksum in files:
            path = (directory / name).resolve()
            if not path.is_relative_to(directory.resolve()) or digest_file(path) != checksum:
                raise ValueError("Local result failed its content hash check")
        return value
    except (OSError, ValueError, KeyError, TypeError) as error:
        print("NODE RENDER: incomplete local cache will be replaced: " + str(error), flush=True)
        manifest.unlink(missing_ok=True)
        return None


def _subset(scene, root, attempt, name, offset, length, total, dimensions, requirements=None,
            cache_scope=None, producer=None):
    import bpy
    if length < 1:
        return None
    scope = cache_scope or {"version": VERSION, "attempt": str(attempt.resolve()), "name": name,
                            "offset": offset, "length": length, "total": total,
                            "dimensions": dimensions, "requirements": requirements}
    local = storage.local_directory(scope)
    output = local / "samples.exr"
    destination = attempt / (name + ".exr")

    def validate(path):
        metadata = exr.inspect(path, length, total=total, patch=True, dimensions=dimensions)
        if requirements is not None:
            metadata['output_validation'] = exr.validate_output_pixels(path, requirements, metadata)
        else:
            exr_zip.scan(path, lambda data, channels: None)
        return metadata

    with shared_lock(local / "render.lock"):
        record = _cached_record(local, scope, lambda record: [("samples.exr", record["part"]["sha256"])])
        reused = record is not None
        if record is None:
            scene.cycles.sample_offset = offset
            scene.cycles.sample_subset_length = length
            scene.render.filepath = str(output)
            started_at = time.time()
            start = time.monotonic()
            if "FINISHED" not in bpy.ops.render.render(write_still=False):
                raise RuntimeError("Sample render was cancelled")
            seconds = time.monotonic() - start
            saved = image_io.save_result(scene, output, validate)
            metadata = saved.pop("metadata")
            timing = metadata.get("timing", {})
            sampling_seconds = timing.get("render_seconds") if timing.get("usable_for_rates") else None
            if sampling_seconds is not None and sampling_seconds > seconds + timing.get("aggregate_quantization_seconds", .01):
                sampling_seconds = None
            checksum_start = time.monotonic()
            checksum = digest_file(output)
            saved["validation_seconds"] += time.monotonic() - checksum_start
            part = {"offset": offset, "length": length, "sha256": checksum, "seconds": seconds,
                    "sampling_seconds": sampling_seconds,
                    "timing_source": "cycles-exr" if sampling_seconds is not None else "render-call-proxy",
                    "quantization_seconds": timing.get("aggregate_quantization_seconds", .01),
                    "started_at": started_at, "completed_at": time.time(), "metadata": metadata,
                    **saved, **(producer or {})}
            record = {"scope": scope, "part": part}
            atomic_json(local / "result.json", record)
        else:
            print("NODE RENDER: reusing locally validated samples; retrying transfer only", offset, length, flush=True)
        part = dict(record["part"])
        transfer = storage.publish_file(output, destination, part["sha256"])
        part.update(file=destination.relative_to(root).as_posix(), transfer_seconds=transfer["seconds"],
                    transfer_attempts=transfer["attempts"], reused_local_result=reused,
                    published_at=time.time(), storage_mode="local-validated-atomic-transfer")
        return part


def _initial_plan(scene, cfg, history, registrations):
    compatibility = inspect_scene(scene)
    count, total = len(registrations), cfg["samples"]
    supported = compatibility["supported"] and total >= count and scene.cycles.samples == total
    if not supported:
        reasons = compatibility["reasons"] or ["Frame sample count differs from the cooperative budget, or fewer samples than nodes"]
        return {"mode": "whole", "reasons": reasons, "source": "native", "estimates": []}
    plan = decide_plan(history, registrations, total,
                       force_calibration=cfg.get("learning_mode") == "REFRESH")
    plan["mode"] = "samples"
    return plan


def _expand_allocation(allocation, cfg, active_slots):
    by_slot = dict(zip(active_slots, allocation))
    return [dict(by_slot[index], slot=index) if index in by_slot else {
        "slot": index, "node_id": node["id"], "offset": cfg["samples"], "length": 0,
        "predicted_seconds": 0.0, "confidence": 0.0,
        "reason": "not ready before the bounded readiness deadline"}
        for index, node in enumerate(cfg["nodes"])]


def _register_plan(directory, scene, cfg, context, history, slot, task_id, token, render_key):
    wait_seconds = max(0.0, min(600.0, float(cfg.get("readiness_timeout", 90))))
    deadline = time.monotonic() + wait_seconds
    with transaction(directory) as state:
        if state["render_key"] != render_key:
            raise RuntimeError("Workers disagree on Blender build, scene, or render settings")
        if state["tickets"][task_id]["token"] != token:
            raise RuntimeError("A newer retry owns this task")
        registration = {
            "node_id": context["node_id"], "profile_key": context["profile_key"],
            "context": context, "verified": True, "task_id": task_id, "token": token,
            "registered_at": time.time()}
        registration["estimate"] = decide_plan(history, [registration], cfg["samples"])["estimates"][0]
        state.setdefault("registrations", {})[str(slot)] = registration
        if state.get("plan") is not None:
            return state["plan"]
    next_notice = time.monotonic() + 10
    while True:
        with transaction(directory) as state:
            if state["tickets"][task_id]["token"] != token:
                raise RuntimeError("A newer retry owns this task")
            if state.get("plan") is not None:
                return state["plan"]
            registrations = state["registrations"]
            if len(registrations) == state["slot_count"] or time.monotonic() >= deadline:
                active_slots = sorted(int(key) for key in registrations)
                seen_nodes, unique_slots = set(), []
                for index in active_slots:
                    node_id = registrations[str(index)]["node_id"]
                    if node_id not in seen_nodes:
                        seen_nodes.add(node_id)
                        unique_slots.append(index)
                active_slots = unique_slots
                actual = [registrations[str(index)] for index in active_slots]
                plan = _initial_plan(scene, cfg, history, actual)
                plan.update(active_slots=active_slots, registered_slots=active_slots,
                            readiness_timeout=wait_seconds,
                            readiness_complete=len(active_slots) == state["slot_count"])
                if not plan["readiness_complete"]:
                    plan.setdefault("reasons", []).append({"code": "readiness_timeout",
                        "message": "Only verified ready computers received work; late tasks have an empty share."})
                if plan["mode"] == "whole":
                    plan["whole_slot"] = active_slots[0]
                elif plan.get("calibration"):
                    required = plan["calibration"].get("node_ids", [item["context"]["node_id"] for item in actual])
                    plan["calibration_slots"] = [index for index in active_slots
                        if registrations[str(index)]["node_id"] in required]
                elif plan.get("allocation") is not None:
                    plan["allocation"] = _expand_allocation(plan["allocation"], cfg, active_slots)
                state["plan"] = plan
                print("NODE RENDER PLAN:", json.dumps(plan, ensure_ascii=False), flush=True)
                return plan
        if time.monotonic() >= next_notice:
            print("NODE RENDER: waiting for selected computers to verify their saved configuration", flush=True)
            next_notice = time.monotonic() + 10
        time.sleep(0.1)


def _calibrated_allocation(directory, cfg, slot, token, task_id, measured, identity):
    with transaction(directory) as state:
        if state["tickets"][task_id]["token"] != token:
            raise RuntimeError("Superseded calibration attempt")
        if measured is not None:
            registration = state["registrations"][str(slot)]
            same_producer = (measured["producer_id"] == identity["id"] and
                             measured["history_context"]["profile_key"] == registration["profile_key"])
            if same_producer:
                model = model_from_observation(_part_observation(cfg, measured), planning_state="warm")
                model.update(node_id=identity["id"], source="current-frame-pilot", timing_source=measured["timing_source"])
                if model["seconds_per_sample"] is None:
                    model.update(seconds_per_sample=measured["seconds"] / measured["length"],
                                 overhead_seconds=measured["save_seconds"] + measured.get("validation_seconds", 0) + measured.get("transfer_seconds", 0),
                                 confidence=.2, reason="Only render-call proxy timing was available for this pilot")
            else:
                model = dict(registration["estimate"])
                model["source"] = "replacement-node-history" if model.get("cache_hit") else "replacement-node-unmeasured"
                model["reason"] = "Saved samples belong to a different producer; their speed is not assigned to the replacement computer"
            state.setdefault("measurements", {})[str(slot)] = model
    deadline = time.monotonic() + max(0.0, min(900.0, float(cfg.get("calibration_timeout", 180))))
    next_notice = time.monotonic() + 10
    while True:
        with transaction(directory) as state:
            if state["tickets"][task_id]["token"] != token:
                raise RuntimeError("A newer retry owns this calibration task")
            plan = state["plan"]
            if plan.get("allocation") is not None:
                return plan
            measurements = state.get("measurements", {})
            active_slots = plan["active_slots"]
            required_slots = plan.get("calibration_slots", active_slots)
            if all(str(index) in measurements for index in required_slots) or time.monotonic() >= deadline:
                models = []
                for rank, index in enumerate(active_slots):
                    fallback = plan["estimates"][rank]
                    model = dict(measurements.get(str(index), fallback))
                    model["node_id"] = state["registrations"][str(index)]["node_id"]
                    models.append(model)
                remainder = cfg["samples"] - plan["calibration"]["reserved"]
                allocation = build_plan(remainder, models, allow_skip=False)
                for item in allocation:
                    item["offset"] += plan["calibration"]["reserved"]
                plan["allocation"] = _expand_allocation(allocation, cfg, active_slots)
                plan["measured_slots"] = sorted(int(key) for key in measurements)
                plan["calibration_estimates"] = models
                if len(measurements) < len(required_slots):
                    plan.setdefault("reasons", []).append({"code": "calibration_timeout",
                        "message": "Calibration deadline reached; missing rates remain provisional and retries keep their exact intervals."})
                print("NODE RENDER ALLOCATION:", json.dumps(plan["allocation"]), flush=True)
                return plan
        if time.monotonic() >= next_notice:
            print("NODE RENDER: waiting for reusable pilot samples from other computers", flush=True)
            next_notice = time.monotonic() + 10
        time.sleep(0.2)


def _whole_frame(scene, root, attempt, cache_scope=None):
    import bpy
    render = scene.render
    render.use_file_extension = True
    render.use_overwrite = True
    render.use_placeholder = False
    scope = cache_scope or {"version": VERSION, "kind": "whole", "attempt": str(attempt.resolve())}
    local = storage.local_directory(scope)
    with shared_lock(local / "render.lock"):
        record = _cached_record(local, scope, lambda value: [(item["local_name"], item["sha256"])
                                                            for item in value["whole"]["files"]])
        reused = record is not None
        if record is None:
            work = local / uuid.uuid4().hex
            work.mkdir()
            output = work / ("final" + render.file_extension)
            original_path = render.filepath
            render.filepath = str(output)
            try:
                started = time.monotonic()
                if "FINISHED" not in bpy.ops.render.render(write_still=True):
                    raise RuntimeError("Complete-frame render was cancelled")
                elapsed = time.monotonic() - started
                expected_count = (sum(view.use for view in render.views)
                    if render.use_multiview and render.image_settings.views_format == "INDIVIDUAL" else 1)

                def validate_outputs(unused):
                    outputs = [path for path in sorted(work.glob("final*"))
                               if path.is_file() and path.suffix.lower() == output.suffix.lower()]
                    if len(outputs) != expected_count:
                        raise ValueError("Complete-frame renderer did not save every expected view")
                    checked = []
                    for path in outputs:
                        validation = image_io.validate_image(path)
                        with path.open("r+b") as stream:
                            os.fsync(stream.fileno())
                        checked.append({"local_name": path.relative_to(local).as_posix(), "sha256": digest_file(path),
                                        "suffix": path.name[len("final"):], "validation": validation})
                    return checked

                validation_started = time.monotonic()
                render_attempts = 1
                try:
                    files = validate_outputs(output)
                    validation_seconds = time.monotonic() - validation_started
                    save_attempts = 1
                except (OSError, ValueError, RuntimeError) as error:
                    if render.use_multiview:
                        print("NODE RENDER SAVE: retrying the native multiview render after a local save failure: " +
                              str(error), flush=True)
                        retry_start = time.monotonic()
                        if "FINISHED" not in bpy.ops.render.render(write_still=True):
                            raise RuntimeError("Complete-frame retry was cancelled")
                        elapsed += time.monotonic() - retry_start
                        validation_started = time.monotonic()
                        files = validate_outputs(output)
                        validation_seconds = time.monotonic() - validation_started
                        render_attempts = save_attempts = 2
                    else:
                        saved = image_io.save_result(scene, output, validate_outputs)
                        files = saved["metadata"]
                        elapsed += saved["save_seconds"]
                        validation_seconds = saved["validation_seconds"]
                        save_attempts = saved["save_attempts"] + 1
                record = {"scope": scope, "whole": {"files": files, "seconds": elapsed,
                          "validation_seconds": validation_seconds, "save_attempts": save_attempts,
                          "render_attempts": render_attempts,
                          "extension": render.file_extension}}
                atomic_json(local / "result.json", record)
            finally:
                render.filepath = original_path
        else:
            print("NODE RENDER: reusing locally validated complete frame; retrying transfer only", flush=True)
        files, transfer_seconds = [], 0.0
        for item in record["whole"]["files"]:
            source = local / item["local_name"]
            destination = attempt / ("final" + item["suffix"])
            transfer = storage.publish_file(source, destination, item["sha256"])
            transfer_seconds += transfer["seconds"]
            files.append({"file": destination.relative_to(root).as_posix(), "sha256": item["sha256"],
                          "suffix": item["suffix"], "validation": item["validation"]})
        return dict(record["whole"], file=files[0]["file"], sha256=files[0]["sha256"], files=files,
                    transfer_seconds=transfer_seconds, reused_local_result=reused,
                    storage_mode="local-validated-atomic-transfer")


def _part(scene, cfg, root, directory, attempt, checkpoints, task_id, token,
          name, offset, length, dimensions, context, identity, call_state, cold_setup=None, profile=None,
          requirements=None):
    if length < 1:
        return None
    saved = checkpoints.get(name)
    if saved is not None:
        if saved.get("offset") != offset or saved.get("length") != length:
            raise RuntimeError("Checkpoint interval does not match this immutable plan")
        verify_receipt(root, {"parts": [saved]})
        metadata = exr.inspect(root / saved["file"], length, dimensions=dimensions)
        if requirements is not None:
            exr.validate_output_pixels(root / saved["file"], requirements, metadata)
        print("NODE RENDER: reused completed", name, "samples", offset, length, flush=True)
        return saved
    producer = {"history_context": context, "producer_id": identity["id"], "producer_name": identity["name"],
                "phase": name, "call_state": call_state}
    if profile is not None:
        producer["producer_profile"] = profile
    if cold_setup is not None:
        producer["cold_setup_seconds"] = cold_setup
    scope = _cache_scope(cfg, identity, task_id, context, read_json(directory / "state.json")["render_key"], "samples")
    scope.update(name=name, offset=offset, length=length, total=cfg["samples"],
                 dimensions=dimensions, requirements=requirements)
    try:
        part = _subset(scene, root, attempt, name, offset, length, cfg["samples"], dimensions,
                       requirements=requirements, cache_scope=scope, producer=producer)
    except exr.NonFinitePassError as error:
        raise exr.NonFinitePassError(identity['name'] + ' ' + name + ': ' + str(error)) from error
    for key, value in producer.items():
        part.setdefault(key, value)
    checkpoint_ticket(directory, task_id, token, name, part)
    _clear_local_result(scope)
    return part


def _part_observation(cfg, part):
    context = part["history_context"]
    identity = {"id": part["producer_id"], "name": part["producer_name"]}
    io_seconds = part["save_seconds"] + part.get("validation_seconds", 0) + part.get("transfer_seconds", 0)
    event = f'{cfg["job_id"]}:{cfg["frame"]}:{part["offset"]}:{part["length"]}:{part["phase"]}'
    observation = _observation(context, cfg, identity, "production" if part["phase"] == "production" else "pilot",
                               part["length"], part["seconds"] + io_seconds, event)
    observation.update(timing_version=2, timing_source=part["timing_source"],
                       sampling_seconds=part.get("sampling_seconds"),
                       render_call_seconds=part["seconds"], io_seconds=io_seconds,
                       quantization_seconds=part.get("quantization_seconds", .01),
                       call_state=part["call_state"], timestamp=part["completed_at"])
    if part.get("cold_setup_seconds") is not None:
        observation["cold_setup_seconds"] = part["cold_setup_seconds"]
    return observation


def _learn_part(history_dir, cfg, part):
    if part:
        _learn(history_dir, _part_observation(cfg, part))


def render_samples(scene, cfg, root, history_dir, identity, task_id):
    started = time.monotonic()
    context, profile = _context(scene, cfg, identity)
    _remember_profile(cfg, context, profile, identity)
    directory = root / ("frame_%06d" % cfg["frame"])
    history = load_observations(history_dir)
    denoise = denoise_settings(scene)
    initial = {"schema": 2, "job_id": cfg["job_id"], "frame": cfg["frame"],
               "config_hash": digest_json(cfg), "slot_count": len(cfg["nodes"]),
               "render_key": _render_key(scene, context),
               "plan": None}
    ticket, finished = claim_slot(directory, task_id, identity["id"],
                                  [node["id"] for node in cfg["nodes"]], initial)
    if finished:
        verify_receipt(root, ticket["receipt"])
        for part in ticket["receipt"].get("parts", []):
            _learn_part(history_dir, cfg, part)
        print("NODE RENDER: reused committed task", task_id, flush=True)
        return
    slot, token = ticket["slot"], ticket["token"]
    plan = _register_plan(directory, scene, cfg, context, history, slot, task_id, token, initial["render_key"])
    planning_seconds = time.monotonic() - started
    attempt = directory / "attempts" / token
    attempt.mkdir(parents=True)
    receipt = {"slot": slot, "node_id": identity["id"], "node_name": identity["name"],
               "host": socket.gethostname(), "profile": profile, "profile_key": context["profile_key"],
               "render_key": initial["render_key"], "attempts": ticket["attempts"],
               "planning_seconds": planning_seconds,
               "parts": [], "denoise": denoise, "mode": plan["mode"],
               "started_at": time.time() - planning_seconds}
    if plan["mode"] == "whole":
        whole_scope = _cache_scope(cfg, identity, task_id, context, initial["render_key"], "whole")
        if slot == plan.get("whole_slot", 0):
            receipt["whole"] = _whole_frame(scene, root, attempt, cache_scope=whole_scope)
        receipt["seconds"] = time.monotonic() - started
        commit_ticket(directory, task_id, token, receipt)
        if slot == plan.get("whole_slot", 0):
            _clear_local_result(whole_scope)
        if (slot == plan.get("whole_slot", 0) and _whole_timing_is_exact(scene)
                and receipt["whole"].get("render_attempts", 1) == 1):
            _learn(history_dir, _observation(
                with_regime(context, "whole-frame"), cfg, identity, "production", scene.cycles.samples, receipt["whole"]["seconds"],
                f'{cfg["job_id"]}:{cfg["frame"]}:{slot}:whole'))
        return
    if slot not in plan["active_slots"]:
        empty = {"slot": slot, "node_id": identity["id"], "offset": cfg["samples"], "length": 0,
                 "predicted_seconds": 0, "reason": "not ready before the readiness deadline"}
        receipt.update(seconds=time.monotonic() - started, allocation=empty,
                       completed_at=time.time(), skipped_reason="not ready when the plan was frozen")
        commit_ticket(directory, task_id, token, receipt)
        return
    dimensions = [max(1, scene.render.resolution_x * scene.render.resolution_percentage // 100),
                  max(1, scene.render.resolution_y * scene.render.resolution_percentage // 100)]
    requirements = exr.output_requirements(scene, denoise)
    receipt['output_requirements'] = requirements
    _prepare_samples(scene, cfg["samples"], denoise)
    checkpoints = ticket.get("checkpoints", {})
    cold_setup = None
    if plan["calibration"]:
        calibration = plan["calibration"]
        measure_slots = plan.get("calibration_slots", plan["active_slots"])
        measured = None
        if slot in measure_slots:
            length = calibration["samples_per_node"]
            offset = measure_slots.index(slot) * length
            measured = _part(scene, cfg, root, directory, attempt, checkpoints, task_id, token,
                             "pilot", offset, length, dimensions, context, identity, "cold", profile=profile,
                             requirements=requirements)
            receipt["parts"].append(measured)
            if measured.get("sampling_seconds") is not None:
                cold_setup = max(0.0, measured["seconds"] - measured["sampling_seconds"])
            _learn_part(history_dir, cfg, measured)
        wait_started = time.monotonic()
        plan = _calibrated_allocation(directory, cfg, slot, token, task_id, measured, identity)
        receipt["calibration_wait_seconds"] = time.monotonic() - wait_started
    allocation = plan["allocation"][slot]
    performed_pilot = plan["calibration"] and slot in plan.get("calibration_slots", plan["active_slots"])
    call_state = "warm" if performed_pilot and "pilot" not in checkpoints else "cold"
    production = _part(scene, cfg, root, directory, attempt, checkpoints, task_id, token,
                       "production", allocation["offset"], allocation["length"], dimensions,
                       context, identity, call_state, cold_setup, profile, requirements=requirements)
    if production:
        receipt["parts"].append(production)
    receipt["seconds"] = time.monotonic() - started
    receipt["allocation"] = allocation
    receipt["completed_at"] = time.time()
    commit_ticket(directory, task_id, token, receipt)
    _learn_part(history_dir, cfg, production)
    print("NODE RENDER: committed", identity["name"], allocation, flush=True)


def verify_receipt(root, receipt):
    whole = receipt.get("whole")
    files = whole.get("files", [whole]) if whole else []
    for item in receipt["parts"] + files:
        file = (root / item["file"]).resolve()
        if not file.is_relative_to(root.resolve()) or not file.is_file():
            raise RuntimeError("Receipt points outside this job or to a missing result")
        if digest_file(file) != item["sha256"]:
            raise RuntimeError("Rendered result failed its content hash check")


def _publish(root, output, frame, suffix=None, expected_sha256=None):
    result_dir = root / "frames"
    result_dir.mkdir(exist_ok=True)
    suffix = output.suffix if suffix is None else suffix
    if "/" in suffix or "\\" in suffix:
        raise ValueError("Invalid view filename suffix")
    destination = result_dir / ("frame_%06d" % frame + suffix)
    storage.publish_file(output, destination, expected_sha256, replace_existing=True)
    return destination


def _published_valid(root, record):
    if not isinstance(record, dict):
        return False
    items = record.get("outputs", [record])
    if not isinstance(items, list) or not items:
        return False
    try:
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("output"), str) or not item["output"]:
                return False
            checksum = item.get("sha256")
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                return False
            output = (root / item["output"]).resolve()
            if not output.is_relative_to(root.resolve()) or not output.is_file() or output.stat().st_size == 0:
                return False
            if digest_file(output) != checksum:
                return False
    except (OSError, ValueError, TypeError):
        return False
    return True


def _publish_whole(root, whole, frame):
    records = []
    for item in whole.get("files", [whole]):
        output = _publish(root, root / item["file"], frame, item.get("suffix"), item["sha256"])
        records.append({"output": output.relative_to(root).as_posix(), "sha256": digest_file(output)})
    return records


def _merge_locally(scene, cfg, root, identity, task_id, state, receipts, parts):
    context = with_regime(scene_context(scene, cfg["project_key"]), "cooperative")
    denoise = receipts[0]["denoise"]
    if any(receipt["denoise"] != denoise for receipt in receipts):
        raise RuntimeError("Workers used different denoising settings")
    requirements = exr.output_requirements(scene, denoise)
    if any(receipt.get('output_requirements', requirements) != requirements for receipt in receipts):
        raise RuntimeError('Workers used different output pass requirements')
    scope = _cache_scope(cfg, identity, task_id, context, state["render_key"], "merge")
    scope.update(parts=[{key: part[key] for key in ("offset", "length", "sha256")} for part in parts],
                 requirements=requirements, denoise=denoise)
    local = storage.local_directory(scope)
    with shared_lock(local / "render.lock"):
        record = _cached_record(local, scope, lambda value: [
            (value["linear"], value["linear_sha256"]), (value["output"], value["output_sha256"])])
        if record is None:
            inputs, metadata, fetch_seconds = [], None, 0.0
            for part in parts:
                cached = local / "inputs" / (part["sha256"] + ".exr")
                fetched = storage.fetch_file(root / part["file"], cached, part["sha256"])
                fetch_seconds += fetched["seconds"]
                current = exr.inspect(cached, part["length"])
                signature = {key: current[key] for key in ("dimensions", "channels")}
                if metadata is not None and signature != metadata:
                    raise RuntimeError("Sample files have different dimensions or render passes")
                metadata = signature
                inputs.append(cached)
            linear = local / "merged-linear.exr"
            merge_info = exr.merge_images(inputs, linear, scene)
            exr.inspect(linear, cfg["samples"], dimensions=metadata["dimensions"])
            output = composite(scene, linear, local / "final", denoise)
            validation = image_io.validate_image(output)
            record = {"scope": scope, "linear": linear.name, "linear_sha256": digest_file(linear),
                      "output": output.name, "output_sha256": digest_file(output),
                      "output_validation": validation, "merge_info": merge_info,
                      "fetch_seconds": fetch_seconds}
            atomic_json(local / "result.json", record)
        else:
            print("NODE RENDER: reusing locally validated final image; retrying publication only", flush=True)
        return local, record, scope


def merge_frame(scene, cfg, root, identity, task_id):
    import bpy
    directory = root / ("frame_%06d" % cfg["frame"])
    started = time.monotonic()
    with shared_lock(directory / "merge.lock", timeout=30):
        state, receipts = committed_receipts(directory)
        context = with_regime(scene_context(scene, cfg["project_key"]), "cooperative")
        if _render_key(scene, context) != state["render_key"]:
            raise RuntimeError("Merge worker Blender build or scene settings differ")
        completion = directory / "complete.json"
        if completion.exists():
            try:
                existing = read_json(completion)
                if _published_valid(root, existing):
                    refresh_job_report(root, cfg)
                    print("NODE RENDER: reused completed frame", cfg["frame"], flush=True)
                    return
            except (OSError, ValueError, KeyError, TypeError):
                pass
        for receipt in receipts:
            verify_receipt(root, receipt)
        parts = sorted([part for receipt in receipts for part in receipt["parts"]],
                       key=lambda part: part["offset"])
        merge_info, local_scope = None, None
        if state["plan"]["mode"] == "whole":
            whole = [receipt["whole"] for receipt in receipts if "whole" in receipt]
            if len(whole) != 1:
                raise RuntimeError("Fallback requires exactly one complete-frame result")
            outputs = _publish_whole(root, whole[0], cfg["frame"])
        else:
            exr.validate_intervals(parts, cfg["samples"])
            local, staged, local_scope = _merge_locally(scene, cfg, root, identity, task_id, state, receipts, parts)
            merge_info = staged["merge_info"]
            storage.publish_file(local / staged["linear"], directory / "merged-linear.exr",
                                 staged["linear_sha256"], replace_existing=True)
            published = _publish(root, local / staged["output"], cfg["frame"],
                                 expected_sha256=staged["output_sha256"])
            outputs = [{"output": published.relative_to(root).as_posix(), "sha256": staged["output_sha256"]}]
        published = root / outputs[0]["output"]
        report = {"schema": 2, "version": VERSION, "job_id": cfg["job_id"], "frame": cfg["frame"],
                  "mode": state["plan"]["mode"], "plan": state["plan"], "nodes": receipts,
                  "requested_samples": cfg["samples"],
                  "contributed_samples": sum(p["length"] for p in parts) if state["plan"]["mode"] == "samples" else None,
                  "completed_native_frames": 1 if state["plan"]["mode"] == "whole" else 0,
                  "merge_and_publish_seconds": time.monotonic() - started,
                  "merge_method": merge_info,
                  "output": published.relative_to(root).as_posix(), "sha256": digest_file(published),
                  "outputs": outputs,
                  "storage_mode": "local-validated-atomic-transfer",
                  "status": "completed", "completed_at": time.time()}
        atomic_json(directory / "performance.json", report)
        atomic_json(completion, {key: report[key] for key in ("output", "sha256", "outputs", "status", "frame")})
        refresh_job_report(root, cfg)
        if local_scope is not None:
            _clear_local_result(local_scope)
        print("NODE RENDER COMPLETE:", published, flush=True)


def _frame_guard(cfg, root):
    if cfg.get("_session_token"):
        from sequence import session_guard
        return session_guard(root, cfg["_session_task_id"], cfg["_session_token"], cfg["frame"])
    return nullcontext()


def render_frame(scene, cfg, root, history_dir, identity, task_id):
    with _frame_guard(cfg, root):
        pass
    context, profile = _context(scene, cfg, identity, "whole-frame")
    _remember_profile(cfg, context, profile, identity)
    directory = root / ("frame_%06d" % cfg["frame"])
    token = uuid.uuid4().hex
    config_hash = digest_json({key: value for key, value in cfg.items() if not key.startswith("_")})
    render_key = _render_key(scene, context)
    with _frame_guard(cfg, root), transaction(directory) as state:
        expected = {"job_id": cfg["job_id"], "frame": cfg["frame"],
                    "config_hash": config_hash, "render_key": render_key}
        if state and any(state.get(key) != value for key, value in expected.items()):
            raise RuntimeError("Frame state belongs to another submission or render configuration")
        if state.get("complete"):
            if _published_valid(root, state):
                report = state.get("report")
                if not isinstance(report, dict):
                    try:
                        report = read_json(directory / "performance.json")
                    except (OSError, ValueError):
                        report = {"schema": 2, "version": VERSION, "status": "completed", "mode": "whole",
                                  "job_id": cfg["job_id"], "frame": cfg["frame"],
                                  "node_id": "unknown-producer", "node_name": "Original producer unavailable",
                                  "outputs": state["outputs"], "output": state["output"],
                                  "sha256": state["sha256"], "metadata_recovered": True}
                atomic_json(directory / "performance.json", report)
                if not cfg.get("_session_token"):
                    refresh_job_report(root, cfg)
                return
        state.update(expected, token=token, complete=False)
    attempt = directory / "attempts" / token
    attempt.mkdir(parents=True)
    whole_scope = _cache_scope(cfg, identity, task_id, context, render_key, "whole")
    output = _whole_frame(scene, root, attempt, cache_scope=whole_scope)
    with _frame_guard(cfg, root), transaction(directory) as state:
        if state["token"] != token:
            raise RuntimeError("A newer retry owns this frame")
        outputs = _publish_whole(root, output, cfg["frame"])
        published = root / outputs[0]["output"]
        report = {"schema": 2, "version": VERSION, "status": "completed", "mode": "whole",
                  "job_id": cfg["job_id"], "frame": cfg["frame"], "node_id": identity["id"],
                  "node_name": identity["name"], "profile": profile, "render_seconds": output["seconds"],
                  "output": published.relative_to(root).as_posix(), "sha256": outputs[0]["sha256"],
                  "outputs": outputs,
                  "reasons": inspect_scene(scene)["reasons"],
                  "nodes": [{"node_id": identity["id"], "node_name": identity["name"],
                             "profile": profile, "render_seconds": output["seconds"], "frames": 1}],
                  "completed_at": time.time()}
        atomic_json(directory / "performance.json", report)
        state.update(complete=True, outputs=outputs, output=outputs[0]["output"],
                     sha256=outputs[0]["sha256"], report=report)
    _clear_local_result(whole_scope)
    if not cfg.get("_session_token"):
        refresh_job_report(root, cfg)
    if _whole_timing_is_exact(scene) and output.get("render_attempts", 1) == 1:
        _learn(history_dir, _observation(context, cfg, identity, "production",
            scene.cycles.samples, output["seconds"], f'{cfg["job_id"]}:{cfg["frame"]}:whole'))
    print("NODE RENDER COMPLETE:", published, flush=True)


def _preflight(scene, cfg, root, identity, task_id, phase):
    import bpy
    storage.local_directory({"version": VERSION, "kind": "preflight", "node_id": identity["id"]})
    directory = root / "preflight"
    probe = directory / (uuid.uuid4().hex + ".json")
    token = uuid.uuid4().hex
    try:
        atomic_json(probe, {"token": token})
        if read_json(probe).get("token") != token:
            raise OSError("Shared storage did not return the written probe")
    except OSError as error:
        raise RuntimeError("This Worker cannot write, rename, and read the shared output folder: " + str(root)) from error
    finally:
        probe.unlink(missing_ok=True)
    missing = []
    for library in bpy.data.libraries:
        path = Path(bpy.path.abspath(library.filepath))
        if not path.is_file():
            missing.append(str(path))
    for image in bpy.data.images:
        if image.source != "FILE" or image.packed_file or not image.filepath or image.users == 0:
            continue
        path = Path(bpy.path.abspath(image.filepath, library=image.library))
        if not path.is_file():
            missing.append(str(path))
    # External dependency checks are advisory: Blender can render even when
    # unused images or linked datablocks refer to missing files. Preserve its
    # native behavior, while making potential image differences visible.
    missing = sorted(set(missing))
    if missing:
        print(f"NODE RENDER WARNING: {len(missing)} external asset path(s) not found on "
              f"{identity['name']}; continuing with Blender's native behavior. "
              "Check the final image for missing resources.", flush=True)
        for path in missing:
            print("NODE RENDER WARNING: missing external asset: " + path, flush=True)
    value = {"version": VERSION, "job_id": cfg["job_id"], "node_id": identity["id"],
             "node_name": identity["name"], "task_id": task_id, "phase": phase,
             "blend_loaded": bool(bpy.data.filepath), "runtime_readable": True,
             "shared_output_read_write": True, "local_staging_ready": True, "checked_at": time.time()}
    value["asset_check_scope"] = "external libraries and referenced FILE images; advisory only; Blender and Flamenco handle actual dependencies"
    value["asset_check_policy"] = "warning_only"
    value["missing_external_assets"] = missing
    atomic_json(directory / (task_id + ".json"), value)
    with transaction(root / "job") as state:
        if state and state.get("job_id") != cfg["job_id"]:
            raise RuntimeError("Output folder belongs to a different job")
        if not state:
            state.update(schema=2, version=VERSION, job_id=cfg["job_id"],
                         project_key=cfg["project_key"], label=cfg.get("output_label", ""),
                         created_at=time.time(), submitted_at=cfg.get("submitted_at"),
                         submission_token=cfg.get("submission_token"),
                         requested_samples=cfg["samples"], mode=cfg.get("mode", "STILL"),
                         nodes=cfg["nodes"])
            atomic_json(root / "job.json", state)
    write_submission(_metadata_root(), cfg, root, "running")


def run(cfg, phase, task_id, identity=None, job_root=None):
    import bpy
    scene = bpy.context.scene
    if scene.name != cfg["scene"] or scene.render.engine != "CYCLES":
        raise ValueError("The loaded scene does not match this Cycles job")
    if bpy.app.version < (4, 4, 0):
        raise ValueError("Node Render requires Blender 4.4 or later")
    if cfg.get("version", VERSION) != VERSION:
        raise ValueError("Node Render Manager component and runtime versions differ; reinstall the Manager component")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", task_id) or task_id in {".", ".."}:
        raise ValueError("Invalid task identifier")
    scene.frame_set(cfg["frame"])
    if job_root is not None:
        # Command arguments are OS paths, not Blender-relative paths.
        root = Path(os.path.normpath(job_root))
        if not root.is_absolute():
            raise ValueError("Node Render job root must be an absolute shared path: " + str(root))
        root = root.resolve()
    else:
        root = Path(bpy.path.abspath(scene.render.filepath)).parent.resolve()
    print("NODE RENDER JOB ROOT:", root, flush=True)
    root.mkdir(parents=True, exist_ok=True)
    history_dir = _metadata_root() / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    identity = identity or assigned_worker(cfg["manager_url"], task_id)
    if identity["id"] not in {node["id"] for node in cfg["nodes"]}:
        raise RuntimeError("Assigned worker is not in this submission's selected pool")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", identity["id"]) or identity["id"] in {".", ".."}:
        raise ValueError("Invalid Worker identifier")
    try:
        _preflight(scene, cfg, root, identity, task_id, phase)
        if phase == "samples":
            render_samples(scene, cfg, root, history_dir, identity, task_id)
        elif phase == "merge":
            merge_frame(scene, cfg, root, identity, task_id)
        elif phase == "frame":
            render_frame(scene, cfg, root, history_dir, identity, task_id)
        elif phase == "sequence":
            from sequence import render_sequence
            render_sequence(scene, cfg, root, history_dir, identity, task_id, render_frame)
        elif phase == "sequence-finish":
            from sequence import finish_sequence
            report = finish_sequence(cfg, root)
            report.update(label=cfg.get("output_label", "Node Render"))
            write_report(root, report)
            write_submission(_metadata_root(), cfg, root, "completed")
            print("NODE RENDER COMPLETE:", report["completed_frames"], "frames", root / "frames", flush=True)
        else:
            raise ValueError("Unknown task phase")
        if phase in {"merge", "frame"}:
            count = len(list(root.glob("frame_*/performance.json")))
            if count >= cfg.get("frame_count", 1):
                write_submission(_metadata_root(), cfg, root, "completed")
    except Exception as error:
        try:
            atomic_json(root / "errors" / (task_id + ".json"), {
                "task_id": task_id, "node_id": identity["id"], "phase": phase,
                "error": str(error), "occurred_at": time.time(), "version": VERSION})
            write_submission(_metadata_root(), cfg, root, "task_failed", error=error)
        except (OSError, ValueError):
            pass
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--runtime-path", required=True)
    parser.add_argument("--job-root", required=True)
    parser.add_argument("--phase", choices=("samples", "merge", "frame", "sequence", "sequence-finish"), required=True)
    parser.add_argument("--task-id", required=True)
    arguments = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    run(json.loads(arguments.config), arguments.phase, arguments.task_id, job_root=arguments.job_root)


if __name__ == "__main__":
    main()
