"""Atomic shared state with OS-backed byte-range locks."""

from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import os
import time
import uuid


def filesystem_path(path, extra=0):
    """Use the Windows extended spelling for long absolute filesystem operations."""
    path = Path(path)
    if os.name != "nt":
        return path
    value = os.path.abspath(path)
    if len(value.encode("utf-16-le")) // 2 + extra < 248 or value.startswith("\\\\?\\"):
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def read_json(path):
    with filesystem_path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def atomic_json(path, value):
    path = filesystem_path(path, extra=37)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def replace_file(source, destination):
    deadline = time.monotonic() + 3
    while True:
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def digest_file(path):
    digest = hashlib.sha256()
    with filesystem_path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def digest_json(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


@contextmanager
def shared_lock(path, timeout=30):
    path = filesystem_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if path.stat().st_size == 0:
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
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Shared folder lock timed out: " + str(path))
                time.sleep(0.05)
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


@contextmanager
def transaction(directory):
    directory = Path(directory)
    with shared_lock(directory / "state.lock"):
        path = directory / "state.json"
        previous = read_json(path) if path.exists() else None
        value = deepcopy(previous) if previous is not None else {}
        yield value
        if value != previous:
            atomic_json(path, value)


def claim_slot(directory, task_id, node_id, node_ids, initial):
    token = uuid.uuid4().hex
    with transaction(directory) as state:
        if not state:
            state.update(initial)
            state["tickets"] = {}
        for key in ("job_id", "frame", "config_hash"):
            if state.get(key) != initial.get(key):
                raise RuntimeError("Shared job state belongs to another submission")
        ticket = state["tickets"].get(task_id)
        if ticket and ticket.get("complete"):
            return dict(ticket), True
        if not ticket:
            used = {entry["slot"] for entry in state["tickets"].values()}
            free = [index for index in range(len(node_ids)) if index not in used]
            if not free:
                raise RuntimeError("More render tasks than planned slots")
            preferred = node_ids.index(node_id) if node_id in node_ids else None
            slot = preferred if preferred in free else free[0]
            ticket = {"slot": slot, "attempts": 0}
        ticket.update(token=token, node_id=node_id, complete=False,
                      attempts=ticket["attempts"] + 1)
        state["tickets"][task_id] = ticket
        return dict(ticket), False


def commit_ticket(directory, task_id, token, receipt):
    with transaction(directory) as state:
        current = state["tickets"].get(task_id)
        if current is None or current["token"] != token:
            raise RuntimeError("A newer retry owns this task; this attempt cannot commit")
        current.update(complete=True, receipt=receipt)


def checkpoint_ticket(directory, task_id, token, name, part):
    """Preserve immutable completed intervals across a task retry."""
    with transaction(directory) as state:
        current = state["tickets"].get(task_id)
        if current is None or current["token"] != token or current.get("complete"):
            raise RuntimeError("A newer retry owns this task; this attempt cannot checkpoint")
        checkpoints = current.setdefault("checkpoints", {})
        existing = checkpoints.get(name)
        if existing is not None and existing != part:
            raise RuntimeError("A completed sample interval cannot be replaced")
        checkpoints[name] = part


def committed_receipts(directory):
    state = read_json(Path(directory) / "state.json")
    tickets = list(state["tickets"].values())
    if len(tickets) != state["slot_count"] or not all(t.get("complete") for t in tickets):
        raise RuntimeError("The frame has unfinished or missing task receipts")
    slots = [t["slot"] for t in tickets]
    if sorted(slots) != list(range(state["slot_count"])):
        raise RuntimeError("Duplicate or missing render slot")
    return state, sorted((t["receipt"] for t in tickets), key=lambda r: r["slot"])
