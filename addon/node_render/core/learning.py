"""Persistent timing observations and conservative whole-node allocation."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext


SCHEMA_VERSION = 2
TIMING_VERSION = 2
DEFAULT_RETENTION = 4096
DEFAULT_MAX_AGE_DAYS = 90
MAX_RECORD_BYTES = 65536
_NAME = re.compile(r"^\d{17}_[0-9a-f]{12}_[0-9a-f]{32}_[0-9a-f]{32}\.json$")
_CONTEXT_KEYS = ("node_id", "profile_key", "scene_key", "settings_key", "camera_key")
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


class StaleGenerationError(ValueError):
    """An observation belongs to a performance history that was reset."""


@contextmanager
def _generation_lock(directory, timeout=15):
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    with _LOCKS_GUARD:
        local = _LOCKS.setdefault(str(root.resolve()), threading.RLock())
    with local, (root / ".history-generations.lock").open("a+b") as stream:
        if stream.seek(0, 2) == 0:
            stream.write(b"\0")
            stream.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.lockf(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Performance history is busy; try again")
                time.sleep(0.03)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.lockf(stream.fileno(), fcntl.LOCK_UN, 1, 0)


def _scope(project_key, node_id):
    return hashlib.sha256(_canonical([_text(project_key, "project_key"), _text(node_id, "node_id")])).hexdigest()


def _generation_catalog(directory):
    path = Path(directory) / ".history-generations.json"
    if not path.exists():
        return {"schema": 1, "generations": {}}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema") != 1 or not isinstance(value.get("generations"), dict):
        raise ValueError("Performance reset metadata is invalid; old history will not be reused")
    if any(type(generation) is not int or generation < 0 for generation in value["generations"].values()):
        raise ValueError("Performance reset metadata contains invalid generations")
    return value


def _atomic_bytes(destination, payload):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent, prefix=".pending-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        deadline = time.monotonic() + 3
        while True:
            try:
                os.replace(temporary, destination)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.03)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_generations(directory, project_key, node_ids):
    nodes = list(dict.fromkeys(node_ids))
    if not 1 <= len(nodes) <= 256:
        raise ValueError("Select at least one node")
    with _generation_lock(directory):
        catalog = _generation_catalog(directory)
        return {node: catalog["generations"].get(_scope(project_key, node), 0) for node in nodes}


def reset_performance(directory, project_key, node_ids):
    """Invalidate this project's selected nodes without deleting any files."""
    nodes = list(dict.fromkeys(node_ids))
    if not 1 <= len(nodes) <= 256:
        raise ValueError("Select at least one node to reset")
    with _generation_lock(directory):
        catalog = _generation_catalog(directory)
        result = {}
        for node in nodes:
            key = _scope(project_key, node)
            generation = catalog["generations"].get(key, 0) + 1
            catalog["generations"][key] = generation
            result[node] = generation
        _atomic_bytes(Path(directory) / ".history-generations.json", _canonical(catalog))
        return result


def _finite(value, name, minimum=0.0, positive=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(result) or result < minimum or (positive and result <= 0):
        raise ValueError(f"Invalid {name}")
    return result


def _integer(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"Invalid {name}")
    return value


def _text(value, name, maximum=1024):
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"Invalid {name}")
    return value


def _canonical(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")


def _normalise(record):
    if not isinstance(record, dict):
        raise ValueError("A timing observation must be an object")
    result = dict(record)
    version = result.get("timing_version", 1)
    schema = result.get("schema", SCHEMA_VERSION if version == TIMING_VERSION else 1)
    if schema not in {1, SCHEMA_VERSION} or version not in {1, TIMING_VERSION}:
        raise ValueError("Unsupported timing observation schema")
    result["schema"] = schema
    for key in _CONTEXT_KEYS + ("event_id", "job_id"):
        result[key] = _text(result.get(key), key)
    result["samples"] = _integer(result.get("samples"), "samples", 1)
    if version == TIMING_VERSION:
        result["project_key"] = _text(result.get("project_key"), "project_key")
        result["history_generation"] = _integer(result.get("history_generation", 0), "history_generation")
        result["render_call_seconds"] = _finite(result.get("render_call_seconds"), "render_call_seconds", positive=True)
        result["io_seconds"] = _finite(result.get("io_seconds", 0), "io_seconds")
        result["quantization_seconds"] = _finite(result.get("quantization_seconds", 0.01), "quantization_seconds")
        result["timing_source"] = _text(result.get("timing_source"), "timing_source", 64)
        if result["timing_source"] not in {"cycles-exr", "render-call-proxy"}:
            raise ValueError("Unknown timing source")
        if result["timing_source"] == "cycles-exr":
            result["sampling_seconds"] = _finite(result.get("sampling_seconds"), "sampling_seconds", positive=True)
            tolerance = max(0.05, result["quantization_seconds"], result["render_call_seconds"] * 0.05)
            if result["sampling_seconds"] > result["render_call_seconds"] + tolerance:
                raise ValueError("Cycles phase timing exceeds the measured render call")
        else:
            result["sampling_seconds"] = None
        result["call_state"] = result.get("call_state", "cold")
        if result["call_state"] not in {"cold", "warm"}:
            raise ValueError("Unknown render call state")
        if result.get("cold_setup_seconds") is not None:
            result["cold_setup_seconds"] = _finite(result["cold_setup_seconds"], "cold_setup_seconds")
        if result.get("warm_setup_seconds") is not None:
            result["warm_setup_seconds"] = _finite(result["warm_setup_seconds"], "warm_setup_seconds")
        result["render_seconds"] = result["render_call_seconds"] + result["io_seconds"]
    else:
        result["render_seconds"] = _finite(result.get("render_seconds"), "render_seconds", positive=True)
    result["timestamp"] = _finite(result.get("timestamp"), "timestamp", positive=True)
    result["phase"] = _text(result.get("phase", "production"), "phase", 32)
    if result.get("overhead_seconds") is not None:
        result["overhead_seconds"] = _finite(result["overhead_seconds"], "overhead_seconds")
        if result["overhead_seconds"] >= result["render_seconds"]:
            raise ValueError("Known overhead must be smaller than render_seconds")
    if "frame" in result and (isinstance(result["frame"], bool) or not isinstance(result["frame"], int)):
        raise ValueError("frame must be an integer")
    if "pixels" in result:
        result["pixels"] = _integer(result["pixels"], "pixels", 1)
    if "features" in result and not isinstance(result["features"], dict):
        raise ValueError("features must be an object")
    if len(_canonical(result)) > MAX_RECORD_BYTES:
        raise ValueError("Timing observation is too large")
    return result


def _filename(record):
    digest = lambda value: hashlib.sha256(value).hexdigest()
    stamp = int(record["timestamp"] * 1000)
    if stamp >= 10 ** 17:
        raise ValueError("Observation timestamp is out of range")
    node = digest(record["node_id"].encode("utf-8"))[:12]
    event = digest(record["event_id"].encode("utf-8"))[:32]
    payload = digest(_canonical(record))[:32]
    return f"{stamp:017d}_{node}_{event}_{payload}.json"


def _record_files(directory):
    try:
        return [p for p in Path(directory).iterdir()
                if _NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()]
    except FileNotFoundError:
        return []


def _read_record(path):
    if path.stat().st_size > MAX_RECORD_BYTES:
        raise ValueError("Oversized observation")
    record = _normalise(json.loads(path.read_text(encoding="utf-8")))
    if _filename(record) != path.name:
        raise ValueError("Observation identity does not match its filename")
    return record


def append_observation(directory, record, *, retain=DEFAULT_RETENTION, now=None):
    """Atomically persist one event; repeating its identical payload is harmless.

    Each event has its own content-addressed file. Concurrent distinct events
    cannot overwrite one another. Conflicting copies of an event are rejected
    on append, and ignored on read if concurrent writers created both copies.
    """
    retain = _integer(retain, "retain", 1)
    observation = _normalise(record)
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    guard = _generation_lock(root) if observation.get("timing_version") == TIMING_VERSION else nullcontext()
    with guard:
        if observation.get("timing_version") == TIMING_VERSION:
            catalog = _generation_catalog(root)
            current = catalog["generations"].get(_scope(observation["project_key"], observation["node_id"]), 0)
            if observation["history_generation"] != current:
                raise StaleGenerationError("Performance was reset after this task started; its timing was not added")
        name = _filename(observation)
        destination = root / name
        payload = _canonical(observation)
        if destination.exists() and destination.read_bytes() == payload:
            return False
        event_digest = name.split("_")[2]
        for previous in root.glob(f"*_*_{event_digest}_*.json"):
            if previous == destination or not _NAME.fullmatch(previous.name):
                continue
            try:
                previous_record = _read_record(previous)
            except (OSError, ValueError, TypeError):
                continue
            if previous_record["event_id"] == observation["event_id"]:
                raise ValueError("event_id already exists with a different payload")
        _atomic_bytes(destination, payload)
    if len(_record_files(root)) > retain:
        prune_history(root, retain=retain, now=now)
    return True


def load_observations(directory, *, max_records=2048, max_age_days=DEFAULT_MAX_AGE_DAYS, now=None, include_stale=False):
    """Read recent complete events, excluding corrupt or conflicting entries."""
    max_records = _integer(max_records, "max_records", 1)
    now = time.time() if now is None else _finite(now, "now", positive=True)
    age = _finite(max_age_days, "max_age_days", positive=True) * 86400
    with _generation_lock(directory):
        generations = _generation_catalog(directory)["generations"]
    records = {}
    conflicting = set()
    paths = sorted(_record_files(directory), key=lambda p: p.name, reverse=True)
    for path in paths[:max_records * 4 + 64]:
        try:
            record = _read_record(path)
        except (OSError, ValueError, TypeError, OverflowError):
            continue
        if not now - age <= record["timestamp"] <= now + 300:
            continue
        if not include_stale and record.get("project_key"):
            current = generations.get(_scope(record["project_key"], record["node_id"]), 0)
            if record.get("history_generation", 0) != current:
                continue
        event = record["event_id"]
        if event in records and _canonical(records[event]) != _canonical(record):
            conflicting.add(event)
        else:
            records[event] = record
    result = [record for event, record in records.items() if event not in conflicting]
    result.sort(key=lambda r: (r["timestamp"], r["event_id"]), reverse=True)
    return result[:max_records]


def prune_history(directory, *, retain=DEFAULT_RETENTION, max_age_days=DEFAULT_MAX_AGE_DAYS, now=None):
    """Bound this module's event files without touching other user files."""
    retain = _integer(retain, "retain", 1)
    now = time.time() if now is None else _finite(now, "now", positive=True)
    cutoff = now - _finite(max_age_days, "max_age_days", positive=True) * 86400
    paths = sorted(_record_files(directory), key=lambda p: p.name, reverse=True)
    removed = 0
    for index, path in enumerate(paths):
        if index < retain and int(path.name.split("_")[0]) / 1000 >= cutoff:
            continue
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            pass
    return removed


def _vector(features, key, size):
    value = features.get(key)
    if not isinstance(value, (tuple, list)) or len(value) != size:
        return None
    try:
        result = tuple(float(v) for v in value)
    except (TypeError, ValueError):
        return None
    return result if all(math.isfinite(v) for v in result) else None


def _numeric_values(value, prefix=""):
    result = {}
    if isinstance(value, dict):
        for key, child in value.items():
            result.update(_numeric_values(child, prefix + "/" + str(key)))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            result.update(_numeric_values(child, prefix + "/" + str(index)))
    elif isinstance(value, (int, float)) and math.isfinite(value):
        result[prefix] = float(value)
    return result


def _parameter_change(previous, current, key, relative, absolute):
    if key not in previous or key not in current:
        return False
    left, right = _numeric_values(previous[key]), _numeric_values(current[key])
    all_keys = set(left) | set(right)
    if len(set(left) ^ set(right)) > max(2, len(all_keys) * 0.1):
        return True
    for name in set(left) & set(right):
        a, b = left[name], right[name]
        if name.endswith("/enabled") and bool(a) != bool(b):
            return True
        limit = absolute if 0 <= a <= 1 and 0 <= b <= 1 else max(absolute, relative * max(abs(a), abs(b)))
        if abs(a - b) > limit:
            return True
    return False


def feature_change(previous, current):
    """Detect substantial scene/camera changes; this is a conservative heuristic."""
    previous, current = previous or {}, current or {}
    for key in ("content_key", "geometry_key", "material_key", "lighting_key"):
        if previous.get(key) is not None and current.get(key) is not None and previous[key] != current[key]:
            return {"changed": True, "reason": f"{key} changed", "distance": 1.0}
    for key, relative, absolute in (("material_parameters", 0.25, 0.15), ("light_parameters", 0.35, 0.15),
                                    ("geometry_summary", 0.20, 0.20), ("camera_dof", 0.25, 0.15)):
        if _parameter_change(previous, current, key, relative, absolute):
            return {"changed": True, "reason": f"{key} changed substantially", "distance": 1.0}
    left = _vector(previous, "camera_position", 3)
    right = _vector(current, "camera_position", 3)
    scale = current.get("scene_scale", previous.get("scene_scale", 1.0))
    if left is not None and right is not None and isinstance(scale, (int, float)) and math.isfinite(scale) and scale > 0:
        distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right))) / scale
        if distance > 0.15:
            return {"changed": True, "reason": "camera position changed substantially", "distance": distance}
    left = _vector(previous, "camera_rotation", 4)
    right = _vector(current, "camera_rotation", 4)
    if left is not None and right is not None:
        norm = math.sqrt(sum(v * v for v in left) * sum(v * v for v in right))
        if norm > 1e-12:
            angle = 2 * math.acos(min(1.0, abs(sum(a * b for a, b in zip(left, right))) / norm))
            if angle > math.radians(20):
                return {"changed": True, "reason": "camera rotation changed substantially", "distance": angle}
    for key, relative_limit, absolute_limit in (("camera_fov", 0.25, 0.15), ("camera_ortho_scale", 0.25, 0.0),
                                                ("object_count", 0.1, 8), ("light_count", 0.25, 1)):
        left, right = previous.get(key), current.get(key)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if math.isfinite(left) and math.isfinite(right):
                delta = abs(left - right)
                if delta > max(absolute_limit, relative_limit * max(abs(left), abs(right))):
                    return {"changed": True, "reason": f"{key} changed substantially", "distance": delta}
    return {"changed": False, "reason": "compatible available scene features", "distance": 0.0}


def compatible_features(previous, current):
    return not feature_change(previous, current)["changed"]


def with_regime(context, regime):
    """Keep whole-frame and raw cooperative timings in separate histories."""
    regime = _text(regime, "work_regime", 64)
    result = dict(context)
    original = _text(result.get("base_settings_key", result.get("settings_key")), "settings_key")
    result["base_settings_key"] = original
    result["work_regime"] = regime
    result["settings_key"] = hashlib.sha256(_canonical({"settings": original, "work_regime": regime})).hexdigest()
    return result


def history_context(base_context, project_key, node_id, profile_key, generation=0, regime="cooperative"):
    """Use the same context construction in the interface and each worker."""
    context = with_regime(base_context, regime)
    context.update(project_key=_text(project_key, "project_key"), node_id=_text(node_id, "node_id"),
                   profile_key=_text(profile_key, "profile_key"),
                   history_generation=_integer(generation, "history_generation"))
    return context


def _weighted_median(values, weights):
    pairs = sorted(zip(values, weights), key=lambda pair: pair[0])
    halfway, accumulated = sum(weights) / 2, 0.0
    for value, weight in pairs:
        accumulated += weight
        if accumulated >= halfway:
            return value
    return pairs[-1][0]


_REASONS = {
    "history_hit": "Compatible measured production history is ready",
    "no_history": "No matching performance history is available",
    "profile_unconfirmed": "This node has no confirmed hardware configuration",
    "performance_reset": "Performance was reset for this project and node",
    "project_changed": "The observation belongs to another project",
    "hardware_changed": "The enabled hardware or compute backend changed",
    "scene_changed": "The scene changed",
    "render_settings_changed": "The render workload or timing regime changed",
    "camera_changed": "The active camera changed",
    "shot_changed": "The shot or nearby animation context changed",
    "scene_features_changed": "Scene or camera parameters changed substantially",
    "history_expired": "The matching history is too old",
    "legacy_timing": "Earlier timing records use different measurement semantics",
    "timing_proxy": "Only render-call proxy timing is available",
    "pilot_only": "Calibration is available, but no production observation is confirmed",
    "timing_too_short": "The measured render phase is too short for a stable rate",
    "unstable_history": "Recent observations disagree; a fresh measurement is needed",
    "relative_prior": "Other scenes provide a relative speed prior, not an exact prediction",
}


def _unknown(context, reason_code):
    return {"node_id": context["node_id"], "seconds_per_sample": None, "overhead_seconds": 0.0,
            "warm_overhead_seconds": 0.0, "cold_overhead_seconds": 0.0, "cache_hit": False,
            "relative_speed": 1.0, "confidence": 0.0, "source": "unknown",
            "reason_code": reason_code, "reason": _REASONS[reason_code],
            "observations": 0, "model": "unknown", "timing_version": TIMING_VERSION}


def _mismatch(record, context, now, cutoff):
    checks = [
        (record.get("project_key") == context.get("project_key"), "project_changed"),
        (record.get("history_generation", 0) == context.get("history_generation", 0), "performance_reset"),
        (record["profile_key"] == context["profile_key"], "hardware_changed"),
        (record["scene_key"] == context["scene_key"], "scene_changed"),
        (record["settings_key"] == context["settings_key"] and
         (context.get("pixels") is None or record.get("pixels") is None or context["pixels"] == record["pixels"]), "render_settings_changed"),
        (record["camera_key"] == context["camera_key"], "camera_changed"),
        (record.get("shot_key") == context.get("shot_key") and
         (context.get("frame") is None or record.get("frame") is None or abs(context["frame"] - record["frame"]) <= 8), "shot_changed"),
        (not feature_change(record.get("features"), context.get("features"))["changed"], "scene_features_changed"),
        (cutoff <= record["timestamp"] <= now + 300, "history_expired"),
        (record.get("timing_version", 1) == TIMING_VERSION, "legacy_timing"),
    ]
    for score, (matches, reason) in enumerate(checks):
        if not matches:
            if record.get("timing_version", 1) != TIMING_VERSION and record["scene_key"] == context["scene_key"]:
                return score, "legacy_timing"
            return score, reason
    return len(checks), None


def _measured_cost(record):
    phase = record["sampling_seconds"]
    measured_setup = max(0.0, record["render_call_seconds"] - phase)
    if record["call_state"] == "warm":
        warm = measured_setup + record["io_seconds"]
        warm_source = "measured_warm_call"
    else:
        warm = record.get("warm_setup_seconds", 0.0) + record["io_seconds"]
        warm_source = "measured_warm_setup" if record.get("warm_setup_seconds") is not None else "io_only_unmeasured_sync"
    if record["call_state"] == "warm" and record.get("cold_setup_seconds") is not None:
        cold = record["cold_setup_seconds"] + record["io_seconds"]
        source = "measured_cold_setup"
    else:
        cold = measured_setup + record["io_seconds"]
        source = "measured_cold_call" if record["call_state"] == "cold" else "warm_overhead_proxy"
    return phase / record["samples"], cold, warm, source, warm_source


def _estimate_candidates(candidates, context, now, planning_state):
    production = [r for r in candidates if r["phase"] != "pilot"]
    candidates = (production or candidates)[:16]
    weights = [(0.8 ** rank) * math.exp(-max(0, now - r["timestamp"]) / (30 * 86400))
               for rank, r in enumerate(candidates)]
    costs = [_measured_cost(record) for record in candidates]
    center = _weighted_median([cost[0] for cost in costs], weights)
    deviations = [abs(cost[0] / center - 1) for cost in costs]
    mad = _weighted_median(deviations, weights)
    kept = [(record, weight, cost) for record, weight, cost, deviation in zip(candidates, weights, costs, deviations)
            if deviation <= max(0.25, 4 * mad)]
    rejected_weight = 1 - sum(item[1] for item in kept) / sum(weights)
    recent_stable = len(costs) >= 3 and max(cost[0] for cost in costs[:3]) <= 1.25 * min(cost[0] for cost in costs[:3])
    inconsistent = rejected_weight > 0.35 and not recent_stable
    if len(costs) in {2, 3} and max(cost[0] for cost in costs) > 1.5 * min(cost[0] for cost in costs):
        inconsistent = True
    candidates, weights, costs = map(list, zip(*kept))
    slope = _weighted_median([cost[0] for cost in costs], weights)
    cold = _weighted_median([cost[1] for cost in costs], weights)
    warm = _weighted_median([cost[2] for cost in costs], weights)
    variation = _weighted_median([abs(cost[0] / slope - 1) for cost in costs], weights)
    quantization = _weighted_median([r["quantization_seconds"] / r["sampling_seconds"] for r in candidates], weights)
    duration = _weighted_median([r["sampling_seconds"] for r in candidates], weights)
    samples = _weighted_median([r["samples"] for r in candidates], weights)
    age_days = max(0, now - candidates[0]["timestamp"]) / 86400
    enough_work = samples >= 16 or (samples >= 4 and duration >= 2)
    cache_hit = bool(production and enough_work and quantization <= 0.05 and variation <= 0.20 and not inconsistent and age_days <= 30)
    if not production:
        code = "pilot_only"
    elif not enough_work or quantization > 0.05:
        code = "timing_too_short"
    elif variation > 0.20 or inconsistent:
        code = "unstable_history"
    elif age_days > 30:
        code = "history_expired"
    else:
        code = "history_hit"
    confidence = min(0.95, 0.62 + 0.07 * min(3, len(candidates) - 1))
    confidence = max(0.0, confidence - min(0.4, 2 * variation + 2 * quantization))
    confidence *= math.exp(-age_days / 90)
    if not cache_hit:
        confidence = min(confidence, 0.49)
    return {"node_id": context["node_id"], "seconds_per_sample": slope,
            "overhead_seconds": cold if planning_state == "cold" else warm,
            "cold_overhead_seconds": cold, "warm_overhead_seconds": warm,
            "overhead_source": costs[0][3], "warm_overhead_source": costs[0][4], "cache_hit": cache_hit,
            "relative_speed": 1.0, "confidence": confidence,
            "source": "history" if production else "pilot", "reason_code": code, "reason": _REASONS[code],
            "observations": len(candidates), "model": "cycles-render-phase-v2", "timing_version": TIMING_VERSION,
            "last_timestamp": candidates[0]["timestamp"], "variation": variation,
            "quantization_fraction": quantization, "rejected_weight_fraction": rejected_weight}


def estimate_node(records, context, *, now=None, max_age_days=DEFAULT_MAX_AGE_DAYS, planning_state="cold"):
    """Match versioned measurements and report the exact cache-hit decision."""
    for key in _CONTEXT_KEYS:
        _text(context.get(key), key)
    if planning_state not in {"cold", "warm"}:
        raise ValueError("planning_state must be cold or warm")
    now = time.time() if now is None else _finite(now, "now", positive=True)
    cutoff = now - _finite(max_age_days, "max_age_days", positive=True) * 86400
    if context["profile_key"] in {"unknown", "unseen", "pending"}:
        return _unknown(context, "profile_unconfirmed")
    if context.get("changed"):
        return _unknown(context, "scene_features_changed")
    candidates, proxies, rejected = [], [], []
    for raw in records:
        try:
            record = _normalise(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        if record["node_id"] != context["node_id"]:
            continue
        score, reason = _mismatch(record, context, now, cutoff)
        if reason:
            rejected.append((score, record["timestamp"], reason))
            continue
        if record["timing_source"] == "cycles-exr":
            candidates.append(record)
        else:
            proxies.append(record)
    if not candidates:
        if proxies:
            model = _unknown(context, "timing_proxy")
            model.update(source="proxy", observations=len(proxies),
                         proxy_seconds_per_sample=statistics.median(r["render_call_seconds"] / r["samples"] for r in proxies))
            return model
        reason = max(rejected)[2] if rejected else "performance_reset" if context.get("history_generation", 0) else "no_history"
        return _unknown(context, reason)
    candidates.sort(key=lambda r: r["timestamp"], reverse=True)
    return _estimate_candidates(candidates, context, now, planning_state)


def model_from_observation(record, *, planning_state="warm", now=None):
    observation = _normalise(record)
    context = {key: observation[key] for key in _CONTEXT_KEYS}
    for key in ("project_key", "history_generation", "frame", "pixels", "features", "shot_key"):
        if key in observation:
            context[key] = observation[key]
    return estimate_node([observation], context, planning_state=planning_state, now=now)


def estimate_nodes(records, contexts, *, now=None):
    """Use same-scene models first; retain only cautious relative cross-scene priors."""
    if not contexts:
        return []
    now = time.time() if now is None else _finite(now, "now", positive=True)
    models = [estimate_node(records, context, now=now) for context in contexts]
    profiles = {c["node_id"]: c for c in contexts}
    groups = {}
    for raw in records:
        try:
            record = _normalise(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        context = profiles.get(record["node_id"])
        if context is None or context["profile_key"] != record["profile_key"] or record["phase"] == "pilot":
            continue
        if record.get("timing_version") != TIMING_VERSION or record.get("timing_source") != "cycles-exr":
            continue
        if record.get("project_key") == context.get("project_key") and record.get("history_generation", 0) != context.get("history_generation", 0):
            continue
        if not now - DEFAULT_MAX_AGE_DAYS * 86400 <= record["timestamp"] <= now + 300:
            continue
        key = (record["job_id"], record["scene_key"], record["settings_key"], record.get("frame"), record["camera_key"])
        group = groups.setdefault(key, {})
        if record["node_id"] not in group or group[record["node_id"]]["timestamp"] < record["timestamp"]:
            group[record["node_id"]] = record
    priors = {node: [] for node in profiles}
    reference = contexts[0]["node_id"]
    groups = sorted(groups.values(), key=lambda group: max(r["timestamp"] for r in group.values()))
    for group in groups:
        if len(group) < 2 or reference not in group:
            continue
        rates = {node: r["samples"] / r["sampling_seconds"]
                 for node, r in group.items()}
        baseline = rates[reference]
        for node, rate in rates.items():
            priors[node].append(rate / baseline)
    for model in models:
        values = priors[model["node_id"]]
        if len(values) >= 3:
            model["relative_speed"] = statistics.median(values[-32:])
            if model["seconds_per_sample"] is None:
                model.update(source="cross_scene_prior", confidence=0.25,
                             reason_code="relative_prior", reason=_REASONS["relative_prior"])
    return models


def decide_plan(records, registrations, total_samples, *, now=None, allow_skip=False, force_calibration=False):
    """Return the same history decision and workload split for UI and runtime."""
    total = _integer(total_samples, "total_samples", 1)
    if not registrations or len(registrations) > 32:
        raise ValueError("Planning requires 1–32 registered nodes")
    contexts = [registration["context"] for registration in registrations]
    if len({context["node_id"] for context in contexts}) != len(contexts):
        raise ValueError("Registered node identifiers must be unique")
    estimates = estimate_nodes(records, contexts, now=now)
    reasons = [{"node_id": model["node_id"], "code": model["reason_code"], "message": model["reason"]}
               for model in estimates]
    provisional = any(not registration.get("verified", False) for registration in registrations)
    ready = all(model["cache_hit"] for model in estimates) and not force_calibration
    count = len(estimates)
    measure_nodes = [model["node_id"] for model in estimates if force_calibration or not model["cache_hit"]]
    if ready:
        source, calibration = "history", None
        allocation = build_plan(total, estimates, allow_skip=allow_skip)
    elif count > 1 and total >= max(128, 32 * len(measure_nodes)):
        samples = max(16, min(64, total // (8 * count)))
        source, allocation = "calibration", None
        calibration = {"node_ids": measure_nodes, "samples_per_node": samples, "reserved": samples * len(measure_nodes),
                       "timing_source": "cycles-exr", "reused_samples": True}
    else:
        source, calibration = "balanced", None
        relative = [model if model["cache_hit"] else dict(model, seconds_per_sample=None, overhead_seconds=0.0, confidence=0.0)
                    for model in estimates]
        allocation = build_plan(total, relative, allow_skip=False)
    if force_calibration:
        reasons.append({"node_id": None, "code": "explicit_refresh", "message": "A fresh measurement was explicitly requested"})
    if source == "balanced" and count > 1:
        reasons.append({"node_id": None, "code": "small_budget", "message": "The sample budget is too small to justify extra measurements"})
    return {"source": source, "allocation": allocation, "estimates": estimates, "reasons": reasons,
            "calibration": calibration, "provisional": provisional, "history_hit": ready,
            "total_samples": total, "timing_version": TIMING_VERSION}


def predict_seconds(model, samples):
    samples = _integer(samples, "samples")
    if samples == 0:
        return 0.0
    slope = model.get("seconds_per_sample")
    if slope is None:
        return None
    return _finite(model.get("overhead_seconds", 0), "overhead_seconds") + _finite(slope, "seconds_per_sample", positive=True) * samples


def needs_calibration(estimates, total_samples, *, force=False):
    total_samples = _integer(total_samples, "total_samples")
    missing = len(estimates) if force else sum(not model.get("cache_hit", False) for model in estimates)
    if len(estimates) < 2 or total_samples < max(128, 32 * missing):
        return False
    return bool(force or any(not m.get("cache_hit", False) for m in estimates))


def build_plan(total_samples, estimates, *, allow_skip=True):
    """Allocate contiguous integer ranges at the minimum modeled finish time.

    Unknown machines use equal relative rates, or supplied relative priors,
    anchored to the median known rate when available. Such a mixed pool does
    not receive an absolute time prediction. Low-confidence nodes retain one
    sample each when the sample budget permits.
    """
    total = _integer(total_samples, "total_samples")
    if total > 2 ** 31 - 1 or not estimates or len(estimates) > 256:
        raise ValueError("Invalid pool or sample budget")
    ids, slopes, overheads, confidences, relative = [], [], [], [], []
    for model in estimates:
        node = _text(model.get("node_id"), "node_id")
        if node in ids:
            raise ValueError("Duplicate node_id")
        ids.append(node)
        slope = model.get("seconds_per_sample")
        slopes.append(None if slope is None else _finite(slope, "seconds_per_sample", positive=True))
        overheads.append(_finite(model.get("overhead_seconds", 0), "overhead_seconds"))
        confidence = _finite(model.get("confidence", 0), "confidence")
        if confidence > 1:
            raise ValueError("confidence must be between 0 and 1")
        confidences.append(confidence)
        relative.append(_finite(model.get("relative_speed", 1), "relative_speed", positive=True))
    absolute = all(slope is not None for slope in slopes)
    anchors = [1 / (slope * speed) for slope, speed in zip(slopes, relative) if slope is not None]
    anchor = statistics.median(anchors) if anchors else 1.0
    effective = [slope if slope is not None else 1 / (anchor * speed) for slope, speed in zip(slopes, relative)]
    if any(not math.isfinite(slope) or slope <= 0 for slope in effective):
        raise ValueError("Model rates are out of range")
    mandatory = total >= len(ids) and (not allow_skip or not absolute or min(confidences) < 0.65)
    minimum = [1 if mandatory else 0 for _ in ids]
    if total == 0:
        lengths = [0] * len(ids)
    else:
        lower = max((a + b for a, b, m in zip(overheads, effective, minimum) if m), default=0.0)
        upper = max(lower, min(a + b * total for a, b in zip(overheads, effective)))
        if not math.isfinite(upper):
            raise ValueError("Predicted render duration is out of range")

        def capacity(deadline):
            limits = []
            for a, b, base in zip(overheads, effective, minimum):
                if deadline <= a:
                    limit = 0
                elif deadline >= a + b * total:
                    limit = total
                else:
                    limit = math.floor((deadline - a) / b + 1e-10)
                limits.append(max(base, min(total, limit)))
            return limits

        while sum(capacity(upper)) < total:
            upper = upper * 2 + 1
            if not math.isfinite(upper):
                raise ValueError("Could not bound predicted render duration")
        for _ in range(80):
            middle = (lower + upper) / 2
            if sum(capacity(middle)) >= total:
                upper = middle
            else:
                lower = middle
        capacities = capacity(upper)
        available = [limit - base for limit, base in zip(capacities, minimum)]
        remaining = total - sum(minimum)
        pool = sum(available)
        quotas = [remaining * count / pool if pool else 0 for count in available]
        lengths = [base + math.floor(quota) for base, quota in zip(minimum, quotas)]
        order = sorted(range(len(ids)), key=lambda i: (-(quotas[i] - math.floor(quotas[i])), i))
        for index in order[:total - sum(lengths)]:
            lengths[index] += 1
    result, offset = [], 0
    for index, length in enumerate(lengths):
        prediction = (0.0 if length == 0 else overheads[index] + effective[index] * length) if absolute else None
        result.append({"node_id": ids[index], "offset": offset, "length": length,
                       "predicted_seconds": prediction, "confidence": confidences[index],
                       "reason": "allocated" if length else "no useful share in this sample budget"})
        offset += length
    if offset != total:
        raise RuntimeError("Allocation did not conserve the sample budget")
    return result
