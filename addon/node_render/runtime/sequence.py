"""Persistent Blender sessions for a shared whole-frame animation queue."""

from contextlib import contextmanager
from pathlib import Path
import time
import uuid

from state import atomic_json, digest_file, digest_json, read_json, shared_lock, transaction


def parse_frame_plan(cfg):
    plan = cfg.get("frame_plan")
    if not isinstance(plan, dict):
        raise ValueError("Animation requires a frame_plan object")
    if "frames" in plan:
        if set(plan) != {"frames"} or not isinstance(plan["frames"], list) or not 1 <= len(plan["frames"]) <= 10000:
            raise ValueError("Explicit frame plans contain 1–10000 frames")
        frames = plan["frames"]
        if any(type(frame) is not int for frame in frames):
            raise ValueError("Animation frames must be integers")
        frames = sorted(set(frames))
    else:
        if not {"start", "end"}.issubset(plan) or set(plan) - {"start", "end", "step"}:
            raise ValueError("Regular frame plans use start, end, and step")
        start, end, step = plan["start"], plan["end"], plan.get("step", 1)
        if any(type(value) is not int for value in (start, end, step)) or step < 1 or end < start:
            raise ValueError("Invalid animation range or step")
        if (end - start) // step + 1 > 10000:
            raise ValueError("Submit at most 10000 frames per animation job")
        frames = list(range(start, end + 1, step))
    if not frames or frames[0] < -1048574 or frames[-1] > 1048574:
        raise ValueError("Animation frames are outside Blender's supported range")
    return frames


def _plan(cfg):
    frames = parse_frame_plan(cfg)
    if not isinstance(cfg.get("job_id"), str) or not cfg["job_id"]:
        raise ValueError("Animation requires a job identifier")
    settings = {key: value for key, value in cfg.items() if not key.startswith("_") and key not in {"frame", "frame_plan"}}
    settings["frames"] = frames
    return {"schema": 1, "job_id": cfg["job_id"], "frames": frames,
            "config_hash": digest_json(settings)}


def _completed(state, index):
    bitmap = bytes.fromhex(state["completed_bits"])
    return bool(bitmap[index // 8] & (1 << (index % 8)))


def _mark_completed(state, index):
    bitmap = bytearray.fromhex(state["completed_bits"])
    mask = 1 << (index % 8)
    if not bitmap[index // 8] & mask:
        bitmap[index // 8] |= mask
        state["completed_count"] += 1
    state["completed_bits"] = bitmap.hex()


def _assert_session(state, task_id, token, frame=None):
    session = state.get("sessions", {}).get(task_id)
    if session is None or session.get("token") != token:
        raise RuntimeError("A newer retry owns this animation session")
    if frame is not None:
        claim = state.get("claims", {}).get(task_id)
        if claim is None or claim.get("token") != token or claim.get("frame") != frame:
            raise RuntimeError("This animation session does not own the frame")


@contextmanager
def session_guard(root, task_id, token, frame=None):
    """Fence a frame claim or publication against a newer session retry."""
    directory = Path(root) / "sequence"
    with shared_lock(directory / "state.lock"):
        state = read_json(directory / "state.json")
        _assert_session(state, task_id, token, frame)
        yield


def begin_session(cfg, root, identity, task_id):
    plan = _plan(cfg)
    directory = Path(root) / "sequence"
    token = uuid.uuid4().hex
    with transaction(directory) as state:
        if not state:
            existing = directory / "plan.json"
            if existing.exists() and read_json(existing) != plan:
                raise RuntimeError("Animation queue belongs to another submission")
            atomic_json(existing, plan)
            state.update(schema=1, job_id=cfg["job_id"], config_hash=plan["config_hash"],
                         frame_count=len(plan["frames"]), cursor=0, completed_count=0,
                         completed_bits=bytes((len(plan["frames"]) + 7) // 8).hex(),
                         sessions={}, claims={}, started_at=time.time())
        if state.get("job_id") != cfg["job_id"] or state.get("config_hash") != plan["config_hash"]:
            raise RuntimeError("Animation queue belongs to another submission")
        previous = state["sessions"].get(task_id, {})
        limit = len(cfg.get("nodes", [])) or 32
        if not previous and len(state["sessions"]) >= limit:
            raise RuntimeError("More animation sessions than selected nodes")
        state["sessions"][task_id] = {
            "token": token, "node_id": identity["id"], "node_name": identity.get("name", identity["id"]),
            "attempts": previous.get("attempts", 0) + 1, "finished": False,
            "frames_completed": previous.get("frames_completed", 0), "started_at": time.time(),
        }
    return token


def claim_next(cfg, root, identity, task_id, token):
    plan = _plan(cfg)
    directory = Path(root) / "sequence"
    with transaction(directory) as state:
        if state.get("config_hash") != plan["config_hash"]:
            raise RuntimeError("Animation configuration changed during a session")
        _assert_session(state, task_id, token)
        previous = state["claims"].get(task_id)
        if previous is not None:
            if _completed(state, previous["index"]):
                del state["claims"][task_id]
            else:
                if previous["token"] != token:
                    previous.update(token=token, node_id=identity["id"], attempts=previous["attempts"] + 1)
                return dict(previous)
        index = state["cursor"]
        while index < len(plan["frames"]) and _completed(state, index):
            index += 1
        if index == len(plan["frames"]):
            state["sessions"][task_id]["finished"] = True
            return None
        claim = {"index": index, "frame": plan["frames"][index], "token": token,
                 "node_id": identity["id"], "attempts": 1}
        state["claims"][task_id] = claim
        state["cursor"] = index + 1
        return dict(claim)


def _safe_output(root, item, verify_hash):
    root = root.resolve()
    output = (root / item["output"]).resolve()
    if not output.is_relative_to(root) or not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("Animation output is missing or outside the job folder")
    checksum = item.get("sha256")
    if not isinstance(checksum, str) or len(checksum) != 64:
        raise RuntimeError("Animation output has no valid checksum")
    if verify_hash and digest_file(output) != checksum:
        raise RuntimeError("Animation output failed its checksum verification")
    return {"output": output.relative_to(root).as_posix(), "sha256": checksum}


def _frame_result(cfg, root, frame, verify_hash=False):
    root = Path(root)
    directory = root / ("frame_%06d" % frame)
    state = read_json(directory / "state.json")
    if not state.get("complete") or state.get("job_id") != cfg["job_id"] or state.get("frame") != frame:
        raise RuntimeError("An animation frame has no complete result")
    outputs = state.get("outputs", [{"output": state.get("output"), "sha256": state.get("sha256")}])
    if not isinstance(outputs, list) or not outputs:
        raise RuntimeError("An animation frame has no output files")
    result = {"outputs": [_safe_output(root, item, verify_hash) for item in outputs]}
    report = directory / "performance.json"
    if report.exists():
        saved = read_json(report)
        if saved.get("status") == "completed" and saved.get("job_id") == cfg["job_id"] and saved.get("frame") == frame:
            result["render_seconds"] = saved.get("render_seconds")
            result["rendered_node_id"] = saved.get("node_id")
            result["rendered_node_name"] = saved.get("node_name")
            result["profile"] = saved.get("profile")
    return result


def complete_claim(cfg, root, identity, task_id, token, claim, callback_seconds):
    directory = Path(root) / "sequence"
    result = _frame_result(cfg, root, claim["frame"])
    receipt = dict(result, schema=1, job_id=cfg["job_id"], frame=claim["frame"], index=claim["index"],
                   task_id=task_id, node_id=identity["id"], node_name=identity.get("name", identity["id"]),
                   attempts=claim["attempts"], callback_seconds=callback_seconds, completed_at=time.time())
    with transaction(directory) as state:
        _assert_session(state, task_id, token, claim["frame"])
        current = state["claims"][task_id]
        if current["index"] != claim["index"]:
            raise RuntimeError("Animation frame claim changed")
        atomic_json(directory / "completed" / ("%06d.json" % claim["index"]), receipt)
        _mark_completed(state, claim["index"])
        del state["claims"][task_id]
        state["sessions"][task_id]["frames_completed"] += 1


def render_sequence(scene, cfg, root, history_dir, identity, task_id, render_one):
    """Render multiple claimed frames without loading Blender or the file again.

    The callback must use session_guard around frame-state claim and final
    publication when _session_token is present in its local configuration.
    """
    token = begin_session(cfg, root, identity, task_id)
    completed = []
    while True:
        claim = claim_next(cfg, root, identity, task_id, token)
        if claim is None:
            return completed
        local = dict(cfg, frame=claim["frame"], _session_token=token, _session_task_id=task_id)
        scene.frame_set(claim["frame"])
        with session_guard(root, task_id, token, claim["frame"]):
            pass
        started = time.monotonic()
        try:
            render_one(scene, local, root, history_dir, identity, task_id)
            complete_claim(cfg, root, identity, task_id, token, claim, time.monotonic() - started)
        except Exception as error:
            with transaction(Path(root) / "sequence") as state:
                session = state.get("sessions", {}).get(task_id)
                if session and session.get("token") == token:
                    session["last_error"] = str(error)[:512]
            raise
        completed.append(claim["frame"])


def finish_sequence(cfg, root):
    """Verify every planned frame and publish the completed animation report."""
    root = Path(root)
    plan = _plan(cfg)
    directory = root / "sequence"
    with shared_lock(directory / "finish.lock"):
        state = read_json(directory / "state.json")
        if state.get("config_hash") != plan["config_hash"] or read_json(directory / "plan.json") != plan:
            raise RuntimeError("Animation completion does not match the submitted plan")
        if state["completed_count"] != len(plan["frames"]) or state["claims"]:
            raise RuntimeError("Animation still has incomplete frames")
        receipts = []
        for index, frame in enumerate(plan["frames"]):
            if not _completed(state, index):
                raise RuntimeError("Animation has a missing completed frame")
            receipt = read_json(directory / "completed" / ("%06d.json" % index))
            if receipt.get("job_id") != cfg["job_id"] or receipt.get("frame") != frame or receipt.get("index") != index:
                raise RuntimeError("Animation frame receipt belongs to another plan")
            result = _frame_result(cfg, root, frame, verify_hash=True)
            if result["outputs"] != receipt["outputs"]:
                raise RuntimeError("Published animation output differs from its completed receipt")
            receipts.append(receipt)
        nodes = {}
        for receipt in receipts:
            node_id = receipt.get("rendered_node_id") or receipt["node_id"]
            node = nodes.setdefault(node_id, {"node_id": node_id,
                "node_name": receipt.get("rendered_node_name") or receipt["node_name"],
                "profile": receipt.get("profile") or {},
                "frames": 0, "render_seconds": 0.0, "timed_frames": 0})
            node["frames"] += 1
            elapsed = receipt.get("render_seconds")
            if isinstance(elapsed, (int, float)) and elapsed >= 0:
                node["render_seconds"] += elapsed
                node["timed_frames"] += 1
        report = {"schema": 1, "version": cfg.get("version", "0.4.5"), "job_id": cfg["job_id"],
                  "mode": "sequence", "status": "completed", "requested_frames": len(plan["frames"]),
                  "completed_frames": len(receipts), "frames": receipts, "nodes": list(nodes.values()),
                  "sessions": [{"task_id": task_id, "attempts": value["attempts"],
                                "frames_completed": value["frames_completed"]}
                               for task_id, value in sorted(state["sessions"].items())],
                  "completed_at": time.time()}
        atomic_json(root / "performance.json", report)
        return report
