# SPDX-License-Identifier: GPL-3.0-or-later

import hashlib
import importlib
import ipaddress
import json
import ntpath
import os
import platform
import posixpath
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

VERSION = "0.4.5"
JOB_TYPE = "node-render"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_snapshot_operator = None


class IntegrationError(RuntimeError):
    pass


def normalize_url(value):
    value = str(value).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise IntegrationError("Enter a Manager address beginning with http:// or https://.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise IntegrationError("The Manager address must not contain credentials, a query, or a fragment.")
    try:
        parsed.port
    except ValueError as error:
        raise IntegrationError("The Manager address contains an invalid port.") from error
    return value


def validate_worker_url(value, count):
    hostname = urllib.parse.urlsplit(normalize_url(value)).hostname.lower().rstrip(".")
    loopback = hostname == "localhost" or hostname.endswith(".localhost")
    try:
        address = ipaddress.ip_address(hostname)
        loopback = loopback or address.is_loopback or address.is_unspecified
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            loopback = loopback or address.ipv4_mapped.is_loopback
    except ValueError:
        pass
    if count > 1 and loopback:
        raise IntegrationError("For multiple computers, use the Manager's LAN address instead of localhost or a loopback address.")


def normalize_shared_path(value, system=None):
    value = str(value).strip()
    if not value or any(ord(character) < 32 for character in value):
        raise IntegrationError("Choose an absolute shared output folder; relative project folders are not used.")
    system = system or platform.system()
    if system == "Windows":
        drive, tail = ntpath.splitdrive(value)
        valid_unc = drive.startswith(("\\\\", "//")) and len(drive.replace("\\", "/").strip("/").split("/")) == 2
        if not ntpath.isabs(value) or not (valid_unc or re.fullmatch(r"[A-Za-z]:", drive)):
            raise IntegrationError("Choose a full mapped-drive or UNC shared folder, such as Z:\\Renders.")
        return ntpath.normpath(value)
    if not posixpath.isabs(value) or value.startswith("//"):
        raise IntegrationError("Choose an absolute mounted shared folder. Blender-relative // paths are not used.")
    return posixpath.normpath(value)


def suggested_output_root(storage_location, system=None):
    root = normalize_shared_path(storage_location, system)
    path_module = ntpath if (system or platform.system()) == "Windows" else posixpath
    return path_module.join(root, "NodeRender")


def safe_output_label(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "-", str(value))
    value = re.sub(r"\s+", " ", value).strip(" .-")[:48].rstrip(" .")
    if not value:
        value = "Render"
    if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", value):
        value = "Render-" + value
    return value


def submission_identity(name, now=None):
    now = now or datetime.now(timezone.utc)
    return {"submission_token": str(uuid.uuid4()), "output_label": safe_output_label(name),
            "submitted_at": now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")}


def check_local_output(root):
    root = Path(root)
    probe = root / ".node-render" / "checks" / (uuid.uuid4().hex + ".probe")
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        data = os.urandom(32)
        with probe.open("xb") as stream:
            stream.write(data)
        if probe.read_bytes() != data:
            raise OSError("read-back did not match")
    except OSError as error:
        raise IntegrationError("This computer cannot read and write the output folder: " + str(root) + ". " + str(error)) from error
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass


def read_json_file(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise IntegrationError("The saved report exceeds the supported size.")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise IntegrationError("The saved report is not a JSON object.")
    return value


def _relative_parts(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or any(ord(c) < 32 for c in value):
        raise IntegrationError("The job receipt contains an invalid relative output path.")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise IntegrationError("The job receipt points outside its output folder.")
    return path.parts


def read_submission(root, token):
    token = str(uuid.UUID(token))
    root = Path(root)
    receipt = read_json_file(root / ".node-render" / "submissions" / (token + ".json"))
    if receipt.get("submission_token") != token:
        raise IntegrationError("The output receipt belongs to a different submission.")
    job_root = root.joinpath(*_relative_parts(receipt.get("relative_job_root")))
    output = job_root.joinpath(*_relative_parts(receipt.get("output_relative", "frames")))
    report = job_root.joinpath(*_relative_parts(receipt.get("report_relative", "report.html")))
    return {"job_root": job_root, "output": output, "report": report,
            "status": str(receipt.get("status", "started")), "job_id": str(receipt.get("job_id", ""))}


def cached_profile(root, node_id):
    node_id = str(uuid.UUID(node_id))
    try:
        value = read_json_file(Path(root) / ".node-render" / "profiles" / (node_id + ".json"))
    except (OSError, ValueError, IntegrationError):
        return None
    if value.get("node_id", node_id) != node_id or not isinstance(value.get("profile_key"), str) or not isinstance(value.get("profile", {}), dict):
        return None
    return value


class ManagerClient:
    def __init__(self, url, timeout=3):
        self.url = normalize_url(url)
        self.timeout = timeout

    def request(self, method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.url + path,
            data=body,
            method=method,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise IntegrationError("The Manager response exceeded the supported size.")
                return json.loads(data) if data else None
        except urllib.error.HTTPError as error:
            if error.code in {401, 403}:
                raise IntegrationError("Manager refused access. Check its proxy or network access settings.") from error
            raise IntegrationError(f"Manager returned HTTP {error.code} for {path}.") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise IntegrationError("Cannot reach Flamenco Manager. Check its address and connection.") from error
        except (ValueError, UnicodeError) as error:
            raise IntegrationError("Manager returned an invalid JSON response.") from error

    def require_job_type(self):
        try:
            job_type = self.get("/api/v3/jobs/type/" + JOB_TYPE)
        except IntegrationError as error:
            if "HTTP 404" in str(error):
                raise IntegrationError("Install Manager Component from Advanced, then Refresh Computers. Restart Manager only if the component is still unavailable.") from error
            raise
        if not job_type:
            raise IntegrationError("Install Manager Component from Advanced, then Refresh Computers.")
        if not isinstance(job_type, dict) or not isinstance(job_type.get("settings"), list) or \
                any(not isinstance(item, dict) for item in job_type["settings"]):
            raise IntegrationError("Manager returned an invalid Node Render component description.")
        marker = next((item for item in job_type["settings"]
                       if item.get("key") == "runtime_version"), {})
        if marker.get("default") != VERSION:
            raise IntegrationError("Update Manager Component from Advanced, then Refresh Computers. If the old version remains, restart Manager. This add-on requires version " + VERSION + ".")
        return job_type

    def get(self, path):
        return self.request("GET", path)

    def job_failure(self, job_id, token):
        """A native process can exit before the Worker writes its terminal receipt."""
        job_id = str(uuid.UUID(job_id))
        job = self.get("/api/v3/jobs/" + job_id)
        if not isinstance(job, dict) or job.get("id") != job_id:
            return None
        settings = job.get("settings")
        if not isinstance(settings, dict) or settings.get("submission_token") != token:
            return None
        status = job.get("status")
        if status in {"failed", "canceled"}:
            return f"Manager: {status}. {str(job.get('activity') or 'See View Jobs for the task log.')[:512]}"
        return None

    def post(self, path, payload):
        return self.request("POST", path, payload)

    def worker(self, worker_id):
        result = self.get("/api/v3/worker-mgt/workers/" + urllib.parse.quote(worker_id, safe=""))
        if not isinstance(result, dict) or result.get("id") != worker_id:
            raise IntegrationError("Manager returned mismatched or invalid Worker details. Refresh the computer list.")
        return result

    def workers(self):
        response = self.get("/api/v3/worker-mgt/workers")
        rows = response.get("workers") if isinstance(response, dict) else None
        if not isinstance(rows, list):
            raise IntegrationError("Manager did not return a valid worker list.")
        if len(rows) > 1024:
            raise IntegrationError("This release supports discovery of up to 1024 workers.")
        ids = []
        for row in rows:
            if not isinstance(row, dict):
                raise IntegrationError("Manager returned an invalid worker list.")
            worker_id = row.get("id", "")
            try:
                uuid.UUID(worker_id)
            except (ValueError, TypeError, AttributeError) as error:
                raise IntegrationError("Manager returned an invalid worker ID.") from error
            ids.append(worker_id)
        with ThreadPoolExecutor(max_workers=min(8, len(ids) or 1)) as executor:
            details = list(executor.map(self.worker, ids))
        return sorted(details, key=lambda worker: (worker.get("name", "").casefold(), worker["id"]))

    def discover(self):
        version = self.get("/api/v3/version")
        workers = self.workers()
        storage = self.get("/api/v3/configuration/shared-storage/users/" + platform.system().lower())
        if not isinstance(storage, dict) or not isinstance(storage.get("location"), str):
            raise IntegrationError("Manager did not provide a shared storage location for this computer.")
        return {"version": version, "workers": workers, "storage": storage}

    def ensure_selection_tag(self, worker_ids):
        selected = set(worker_ids)
        if not selected or len(selected) > 32:
            raise IntegrationError("Choose between 1 and 32 computers.")
        workers = self.workers()
        indexed = {worker["id"]: worker for worker in workers}
        for worker_id in selected:
            worker = indexed.get(worker_id)
            if worker is None:
                raise IntegrationError("A selected computer is no longer registered. Refresh the list.")
            if worker.get("status") != "awake":
                raise IntegrationError(f"{worker.get('name', worker_id)} is not awake. Refresh after waking it.")
            if "blender" not in worker.get("supported_task_types", []):
                raise IntegrationError(f"{worker.get('name', worker_id)} does not accept Blender tasks.")

        digest = hashlib.sha256("\n".join(sorted(selected)).encode()).hexdigest()
        description = "node-render:selection:" + digest
        name = "Node Render " + digest[:12]
        response = self.get("/api/v3/worker-mgt/tags")
        tags = response.get("tags", [])
        tag_id = None
        for tag in tags:
            if tag.get("name") != name or tag.get("description") != description:
                continue
            candidate = tag.get("id")
            members = {
                worker["id"] for worker in workers
                if candidate in {item.get("id") for item in worker.get("tags", [])}
            }
            if members <= selected:
                tag_id = candidate
                break

        if not tag_id:
            if any(tag.get("name") == name for tag in tags):
                name += " " + uuid.uuid4().hex[:6]
            tag = self.post("/api/v3/worker-mgt/tags", {"name": name, "description": description})
            tag_id = tag.get("id") if isinstance(tag, dict) else None
            if not tag_id:
                raise IntegrationError("Manager created no usable worker tag.")

        for worker_id in sorted(selected):
            current = self.worker(worker_id)
            existing = {item["id"] for item in current.get("tags", []) if item.get("id")}
            if tag_id not in existing:
                self.post(
                    "/api/v3/worker-mgt/workers/" + worker_id + "/settags",
                    {"tag_ids": sorted(existing | {tag_id})},
                )
            verified = self.worker(worker_id)
            membership = {item.get("id") for item in verified.get("tags", [])}
            if not (existing | {tag_id}).issubset(membership):
                raise IntegrationError("Worker tag membership changed during setup. Refresh and retry.")
        return tag_id, [indexed[worker_id] for worker_id in sorted(selected)]


def official_module(context=None):
    candidates = ["flamenco"]
    if context is not None:
        enabled = list(context.preferences.addons.keys())
        candidates = [name for name in enabled if name == "flamenco" or name.endswith(".flamenco")]
    else:
        candidates += [name for name in sys.modules if name.endswith(".flamenco")]
    if not candidates:
        raise IntegrationError("Install and enable the official Flamenco add-on from your Manager first.")
    try:
        return importlib.import_module(candidates[0])
    except ImportError as error:
        raise IntegrationError("Install and enable the official Flamenco add-on from your Manager first.") from error


def manager_url(context):
    module = official_module(context)
    addon = context.preferences.addons.get(module.__name__)
    if addon is None:
        raise IntegrationError("Enable the official Flamenco add-on in Preferences first.")
    return normalize_url(addon.preferences.manager_url)


def refresh_official(context):
    module = official_module(context)
    comms = importlib.import_module(module.__name__ + ".comms")
    client = comms.flamenco_api_client(manager_url(context))
    message, level = comms.ping_manager(context.window_manager, context.scene, client)
    if level == "ERROR":
        raise IntegrationError(message)


def install_manager_script(directory, addon_directory):
    directory = Path(directory).expanduser().resolve()
    manager = directory.parent if directory.name == "scripts" else directory
    if not any((manager / name).is_file() for name in ("flamenco-manager", "flamenco-manager.exe")):
        raise IntegrationError("Select the folder containing flamenco-manager, or its scripts subfolder.")
    source = Path(addon_directory) / "resources" / "node_render.js"
    if not source.is_file():
        raise IntegrationError("This installation package is incomplete: the Manager script is missing.")
    destination = manager / "scripts" / "node_render.js"
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = source.read_bytes()
    if destination.is_file() and destination.read_bytes() == content:
        return destination
    if destination.exists():
        backup = destination.with_name("node_render." + time.strftime("%Y%m%d-%H%M%S") + ".bak")
        if backup.exists():
            backup = destination.with_name("node_render." + uuid.uuid4().hex[:12] + ".bak")
        shutil.copy2(destination, backup)
    temporary = destination.with_name("." + destination.name + "." + uuid.uuid4().hex)
    try:
        _write_verified(temporary, content)
        os.replace(temporary, destination)
        if destination.read_bytes() != content:
            raise IntegrationError("The Manager component did not pass read-back verification. Any previous version remains in its backup file.")
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def _write_verified(path, content):
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != content:
        raise IntegrationError("Shared storage changed a file while writing it: " + str(path))


def _runtime_matches(directory, files, digest):
    try:
        if (directory / "package.sha256").read_text().strip() != digest:
            return False
        return all((directory / relative).read_bytes() == content for relative, content in files)
    except (OSError, UnicodeError):
        return False


def deploy_runtime(output_root, addon_directory):
    source = Path(addon_directory) / "runtime"
    paths = sorted(path for path in source.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    if not paths or not (source / "worker.py").is_file():
        raise IntegrationError("This installation package is incomplete: runtime files are missing.")
    files = [(path.relative_to(source), path.read_bytes()) for path in paths]
    digest = hashlib.sha256()
    for relative, content in files:
        digest.update(relative.as_posix().encode())
        digest.update(b"\0")
        digest.update(content)
    checksum = digest.hexdigest()
    target = Path(output_root) / ".node-render" / "runtime" / (VERSION + "-" + digest.hexdigest()[:16])
    candidates = [target] + sorted(target.parent.glob(target.name + "-repair-*"), reverse=True)[:16]
    for candidate in candidates:
        if _runtime_matches(candidate, files, checksum):
            return candidate / "worker.py"
    if target.exists():
        target = target.with_name(target.name + "-repair-" + uuid.uuid4().hex[:12])
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + ".install-" + uuid.uuid4().hex)
    try:
        staging.mkdir()
        for relative, content in files:
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            _write_verified(destination, content)
        _write_verified(staging / "package.sha256", (checksum + "\n").encode("ascii"))
        try:
            staging.rename(target)
        except OSError as error:
            if not _runtime_matches(target, files, checksum):
                raise IntegrationError("Could not publish the verified render runtime to shared storage: " + str(error)) from error
        if not _runtime_matches(target, files, checksum):
            raise IntegrationError("The installed render runtime did not pass read-back verification. No render job was submitted.")
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return target / "worker.py"


def _save_job_snapshot(operator, context):
    import bpy

    original = Path(context.blend_data.filepath)
    values = context.scene.get("node_render_submission", {})
    token = str(uuid.UUID(values["submission_token"]))
    folder = original.parent / ".node-render-snapshots" / token
    target = folder / original.name
    experimental = context.preferences.experimental
    linked_flag = getattr(experimental, "use_all_linked_data_direct", None)
    try:
        folder.mkdir(parents=True, exist_ok=False)
        if linked_flag is not None:
            experimental.use_all_linked_data_direct = True
        result = bpy.ops.wm.save_as_mainfile(
            filepath=str(target), copy=True, relative_remap=True, check_existing=False,
        )
        if "FINISHED" not in result or not target.is_file():
            raise OSError("Blender did not create the snapshot")
    except (OSError, RuntimeError) as error:
        raise IntegrationError("Could not create a job snapshot beside the project. Save As to a writable project folder, then submit again. Your original file and backup settings were not changed. " + str(error)) from error
    finally:
        if linked_flag is not None:
            experimental.use_all_linked_data_direct = linked_flag
    context.scene.node_render.last_snapshot = str(target)
    return target


def _ensure_snapshot_operator(context):
    import bpy

    global _snapshot_operator
    if _snapshot_operator is not None:
        return
    module = official_module(context)
    operators = importlib.import_module(module.__name__ + ".operators")
    base = getattr(operators, "FLAMENCO_OT_submit_job", None)
    if base is None or not hasattr(base, "_save_blendfile"):
        raise IntegrationError("This official Flamenco add-on does not expose the supported snapshot submission interface.")
    def on_pack_message(operator, context, message):
        interface = importlib.import_module(module.__name__ + ".bat.interface")
        if isinstance(message, interface.MsgDone) and operator.blendfile_on_farm is not None:
            packed = Path(message.output_path)
            if not packed.is_absolute() or not packed.is_file():
                raise IntegrationError("Flamenco did not produce a readable snapshot in shared storage.")
            operator.blendfile_on_farm = PurePosixPath(packed.as_posix())
        return base._on_bat_pack_msg(operator, context, message)

    _snapshot_operator = type("NODE_RENDER_OT_submit_snapshot", (base,), {
        "__module__": __name__, "bl_idname": "node_render.submit_snapshot",
        "bl_label": "Submit Node Render Snapshot", "bl_options": {"INTERNAL"},
        "_save_blendfile": _save_job_snapshot,
        "_on_bat_pack_msg": on_pack_message,
        "_shaman_checkout_path": lambda operator: PurePosixPath(safe_output_label(operator.job.name)),
    })
    try:
        bpy.utils.register_class(_snapshot_operator)
    except Exception:
        _snapshot_operator = None
        raise


def release_snapshot_operator():
    import bpy

    global _snapshot_operator
    if _snapshot_operator is not None:
        bpy.utils.unregister_class(_snapshot_operator)
        _snapshot_operator = None


def configure_submission(context, values, tag_id):
    import bpy

    refresh_official(context)
    scene = context.scene
    try:
        scene.flamenco_job_type = JOB_TYPE
    except (TypeError, AttributeError) as error:
        raise IntegrationError("Install the Node Render Manager script, then Refresh Computers. Restart Manager if the old job type remains.") from error
    scene["node_render_submission"] = values
    scene.flamenco_job_name = values["job_name"]
    scene.flamenco_worker_tag = tag_id
    settings = scene.flamenco_job_settings
    for name, value in values.items():
        if hasattr(settings, name):
            if settings.is_property_readonly(name):
                if getattr(settings, name) != value:
                    raise IntegrationError("The Manager component does not match this add-on. Update it and Refresh Computers; restart Manager if the old version remains.")
            else:
                setattr(settings, name, value)
        autoeval = "autoeval_" + name
        if hasattr(settings, autoeval):
            setattr(settings, autoeval, False)
    _ensure_snapshot_operator(context)
    mode = "EXEC_DEFAULT" if bpy.app.background else "INVOKE_DEFAULT"
    result = bpy.ops.node_render.submit_snapshot(mode, job_name=safe_output_label(values["job_name"]))
    if "CANCELLED" in result:
        raise IntegrationError("Flamenco did not submit the job. Check its message in the status bar.")
    return result
