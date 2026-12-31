"""Local render staging and verified publication of immutable artifacts."""

from pathlib import Path
import hashlib
import os
import re
import stat
import sys
import tempfile
import time
import uuid

from state import digest_file, digest_json, filesystem_path, shared_lock


class StorageError(RuntimeError):
    pass


class TransferError(StorageError):
    pass


class SourceIntegrityError(TransferError):
    pass


class DestinationConflictError(TransferError):
    pass


# A 4 MiB write failed with EINVAL on the tested Windows SMB client. Bound each
# write, including its final partial block, before committing the temporary file.
TRANSFER_BLOCK = 64 * 1024


def _describe_error(error):
    return (f"{getattr(error, 'operation', 'transfer')} at {getattr(error, 'io_path', error.filename)}: "
            f"{type(error).__name__} errno={error.errno} winerror={getattr(error, 'winerror', None)}: {error}")


_REMOTE_FILESYSTEMS = {
    "9p", "afs", "ceph", "cifs", "davfs", "davfs2", "fuse.glusterfs",
    "fuse.rclone", "fuse.sshfs", "glusterfs", "lustre", "nfs", "nfs4", "smb3", "smbfs",
}


def _windows_local(path):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    volume_path = kernel.GetVolumePathNameW
    volume_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    volume_path.restype = wintypes.BOOL
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes = [wintypes.LPCWSTR]
    drive_type.restype = wintypes.UINT
    volume = ctypes.create_unicode_buffer(32768)
    if not volume_path(str(path), volume, len(volume)):
        raise ctypes.WinError(ctypes.get_last_error())
    return drive_type(volume.value) in {3, 6}


def _mount_unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)


def _is_local(path):
    path = Path(path).resolve()
    if os.name == "nt":
        return _windows_local(path)
    if str(path).startswith("//"):
        return False
    if sys.platform.startswith("linux"):
        try:
            records = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        except OSError:
            return True
        mounted = []
        for record in records:
            before, separator, after = record.partition(" - ")
            fields, filesystem = before.split(), after.split()
            if not separator or len(fields) < 5 or not filesystem:
                continue
            mount = Path(_mount_unescape(fields[4]))
            try:
                path.relative_to(mount)
            except ValueError:
                continue
            mounted.append((len(mount.parts), filesystem[0]))
        if mounted:
            return max(mounted)[1] not in _REMOTE_FILESYSTEMS
    local_flag = getattr(os, "ST_LOCAL", None)
    if local_flag is not None:
        return bool(os.statvfs(path).f_flag & local_flag)
    return True


def _cache_candidates():
    home = Path.home()
    if os.name == "nt":
        appdata = os.environ.get("LOCALAPPDATA")
        if appdata:
            yield Path(appdata) / "NodeRender" / "spool"
        yield home / "AppData" / "Local" / "NodeRender" / "spool"
    elif sys.platform == "darwin":
        yield home / "Library" / "Caches" / "NodeRender" / "spool"
    else:
        cache = os.environ.get("XDG_CACHE_HOME")
        if cache and Path(cache).is_absolute():
            yield Path(cache) / "node-render" / "spool"
        yield home / ".cache" / "node-render" / "spool"
    identity = str(getattr(os, "getuid", lambda: 0)())
    if os.name == "nt":
        identity = hashlib.sha256(str(home).casefold().encode("utf-8")).hexdigest()[:16]
    yield Path(tempfile.gettempdir()) / ("node-render-" + identity) / "spool"


def _writable_local(directory):
    directory = Path(directory).expanduser()
    if not directory.is_absolute():
        raise OSError("Cache location is not absolute")
    ancestor = directory
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if not _is_local(ancestor):
        raise OSError("Cache location is on a network filesystem")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = directory.resolve()
    if not _is_local(directory):
        raise OSError("Cache location resolves to a network filesystem")
    probe = directory / (".write-" + uuid.uuid4().hex)
    try:
        with probe.open("xb") as stream:
            stream.write(b"node-render\n")
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        _remove_temporary(probe)
    return directory


def local_directory(scope, cache_root=None):
    """Return a stable private local directory for one fully specified render scope."""
    key = digest_json({"schema": 1, "scope": scope})
    candidates = [Path(cache_root)] if cache_root is not None else _cache_candidates()
    errors = []
    for candidate in candidates:
        try:
            root = _writable_local(candidate)
            directory = root / key[:2] / key
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            return directory
        except (OSError, RuntimeError) as error:
            errors.append(str(candidate) + ": " + str(error))
    raise StorageError("No writable local disk is available for render staging. " + "; ".join(errors))


def _remove_temporary(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _matches(path, expected, size=None):
    try:
        if size is not None and Path(path).stat().st_size != size:
            return False
        return digest_file(path) == expected
    except FileNotFoundError:
        return False


def _copy_verified(source, temporary, expected, size):
    digest = hashlib.sha256()
    copied = 0
    operation, path = "open source", source
    try:
        with Path(source).open("rb") as reader:
            operation, path = "create temporary", temporary
            with Path(temporary).open("xb", buffering=0) as writer:
                while True:
                    operation, path = "read source", source
                    block = reader.read(TRANSFER_BLOCK)
                    if not block:
                        break
                    operation, path = "write temporary", temporary
                    if writer.write(block) != len(block):
                        raise OSError("Short write while transferring render output")
                    digest.update(block)
                    copied += len(block)
                operation, path = "flush temporary", temporary
                writer.flush()
                operation = "fsync temporary"
                os.fsync(writer.fileno())
                operation = "close temporary"
            operation, path = "close source", source
        if copied != size or digest.hexdigest() != expected:
            raise SourceIntegrityError("Source changed or does not match its validated SHA-256: " + str(source))
        operation, path = "verify temporary SHA-256", temporary
        if not _matches(temporary, expected, size):
            raise OSError("Transferred file failed its SHA-256 readback: " + str(temporary))
    except OSError as error:
        error.operation = f"{operation} (bytes transferred={copied}, block={TRANSFER_BLOCK})"
        error.io_path = str(path)
        raise


def _publication_lock(destination):
    key = hashlib.sha256(destination.name.encode("utf-8")).hexdigest()[:24]
    return destination.parent / (".node-render-publish-" + key + ".lock")


def publish_file(source, destination, expected_sha256=None, attempts=3, replace_existing=False):
    """Copy, verify and atomically expose an artifact; never remove its source."""
    if type(attempts) is not int or not 1 <= attempts <= 5:
        raise ValueError("Transfer attempts must be an integer from 1 to 5")
    source, destination = Path(source), Path(destination)
    if os.path.normcase(os.path.abspath(source)) == os.path.normcase(os.path.abspath(destination)):
        raise ValueError("Staged source and publication destination must be different files")
    source = filesystem_path(source)
    destination = filesystem_path(destination, extra=64)
    started = time.monotonic()
    expected, size = expected_sha256, None
    if expected is not None and (not isinstance(expected, str) or re.fullmatch(r"[0-9a-fA-F]{64}", expected) is None):
        raise ValueError("Expected SHA-256 must contain 64 hexadecimal characters")
    if expected is not None:
        expected = expected.lower()
    errors = []
    last_error = None
    for attempt in range(1, attempts + 1):
        temporary = destination.parent / (".node-render-transfer-" + uuid.uuid4().hex + ".tmp")
        try:
            operation, io_path = "stat source", source
            source_stat = source.stat()
            if not stat.S_ISREG(source_stat.st_mode) or source_stat.st_size <= 0:
                raise SourceIntegrityError("Render output is missing or empty: " + str(source))
            if size is None:
                size = source_stat.st_size
            elif source_stat.st_size != size:
                raise SourceIntegrityError("Source size changed during transfer: " + str(source))
            if expected is None:
                operation = "hash source"
                expected = digest_file(source)
            operation, io_path = "create parent", destination.parent
            destination.parent.mkdir(parents=True, exist_ok=True)
            operation, io_path = "inspect destination", destination
            if _matches(destination, expected, size):
                return {"sha256": expected, "bytes": size, "attempts": attempt,
                        "reused": True, "seconds": time.monotonic() - started}
            if destination.exists() and not replace_existing:
                raise DestinationConflictError("An existing published artifact has different contents: " + str(destination))
            operation, io_path = "copy", temporary
            _copy_verified(source, temporary, expected, size)
            lock = _publication_lock(destination)
            operation, io_path = "acquire publication lock", lock
            with shared_lock(lock, timeout=5):
                operation, io_path = "verify existing destination", destination
                if _matches(destination, expected, size):
                    reused = True
                else:
                    if destination.exists() and not replace_existing:
                        raise DestinationConflictError("Another attempt published different contents: " + str(destination))
                    operation = "rename verified temporary"
                    os.replace(temporary, destination)
                    operation = "stat published destination"
                    if destination.stat().st_size != size:
                        raise OSError("Published file size changed after rename")
                    reused = False
                operation, io_path = "release publication lock", lock
            return {"sha256": expected, "bytes": size, "attempts": attempt,
                    "reused": reused, "seconds": time.monotonic() - started}
        except (SourceIntegrityError, DestinationConflictError):
            raise
        except OSError as error:
            last_error = error
            if not hasattr(error, "operation"):
                error.operation, error.io_path = operation, str(io_path)
            errors.append(_describe_error(error))
            try:
                if expected is not None and _matches(destination, expected, size):
                    return {"sha256": expected, "bytes": size if size is not None else destination.stat().st_size,
                            "attempts": attempt,
                            "reused": True, "seconds": time.monotonic() - started}
            except OSError:
                pass
            if attempt < attempts:
                message = f"NODE RENDER TRANSFER: attempt {attempt} failed; retrying {destination}: {errors[-1]}"
                try:
                    print(message, flush=True)
                except UnicodeEncodeError:
                    # A redirected Windows console can use a narrower encoding than the filesystem.
                    print(message.encode("ascii", "backslashreplace").decode("ascii"), flush=True)
                time.sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))
        finally:
            _remove_temporary(temporary)
    raise TransferError("Transfer failed after " + str(attempts) + " attempts. Source retained at " +
                        str(source) + ". Destination: " + str(destination) + ". " + "; ".join(errors)) from last_error


def fetch_file(source, destination, expected_sha256, attempts=3):
    """Create or repair a local input cache only from SHA-256-verified bytes."""
    return publish_file(source, destination, expected_sha256=expected_sha256,
                        attempts=attempts, replace_existing=True)
