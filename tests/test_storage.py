from pathlib import Path
import ctypes
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon/node_render/runtime"))
import storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "local" / "render é 测试.exr"
        self.source.parent.mkdir()
        self.payload = bytes(range(256)) * 1024 + b"complete-output"
        self.source.write_bytes(self.payload)
        self.sha = hashlib.sha256(self.payload).hexdigest()
        self.destination = self.root / "shared folder" / "output é 测试.exr"
        self.sleeper = mock.patch.object(storage.time, "sleep")
        self.sleep = self.sleeper.start()

    def tearDown(self):
        self.sleeper.stop()
        self.temporary.cleanup()

    def assert_source_preserved(self):
        self.assertEqual(self.source.read_bytes(), self.payload)

    def assert_no_transfer_files(self):
        self.assertEqual(list(self.root.rglob(".node-render-transfer-*.tmp")), [])

    def publish(self, **kwargs):
        return storage.publish_file(self.source, self.destination, self.sha, **kwargs)

    def test_verified_publication_retains_source(self):
        result = self.publish()
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assertEqual(result["sha256"], self.sha)
        self.assertEqual(result["bytes"], len(self.payload))
        self.assertEqual(result["attempts"], 1)
        self.assertFalse(result["reused"])
        self.assert_source_preserved()
        self.assert_no_transfer_files()

    def test_partial_copy_retries_from_complete_source(self):
        original = storage._copy_verified
        calls = []

        def interrupted(source, temporary, expected, size):
            calls.append(temporary)
            if len(calls) == 1:
                temporary.write_bytes(self.payload[:48])
                self.assertFalse(self.destination.exists())
                raise OSError("simulated connection loss")
            return original(source, temporary, expected, size)

        with mock.patch.object(storage, "_copy_verified", side_effect=interrupted):
            result = self.publish()
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(len(set(calls)), 2)
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assert_source_preserved()
        self.assert_no_transfer_files()

    def test_remote_checksum_failure_retries_before_publication(self):
        original = storage.digest_file
        corrupt_once = [True]

        def digest(path):
            if Path(path).name.startswith(".node-render-transfer-") and corrupt_once[0]:
                corrupt_once[0] = False
                self.assertFalse(self.destination.exists())
                return "0" * 64
            return original(path)

        with mock.patch.object(storage, "digest_file", side_effect=digest):
            result = self.publish()
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assert_no_transfer_files()

    def test_retry_survives_unicode_path_on_legacy_windows_console(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict") as log:
            with mock.patch.object(sys, "stdout", log), mock.patch.object(
                storage, "_copy_verified", side_effect=[OSError("connection lost"), mock.DEFAULT],
                wraps=storage._copy_verified
            ):
                result = self.publish()
            log.seek(0)
            message = log.read()
        self.assertIn("connection lost", message)
        self.assertIn(r"\u6d4b\u8bd5", message)
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assert_no_transfer_files()

    def test_transient_rename_failure_retries(self):
        original = storage.os.replace
        calls = []

        def rename(source, destination):
            calls.append(source)
            if len(calls) == 1:
                raise PermissionError("simulated scanner open handle")
            return original(source, destination)

        with mock.patch.object(storage.os, "replace", side_effect=rename):
            result = self.publish()
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assert_source_preserved()

    def test_lost_rename_acknowledgement_is_idempotent(self):
        original = storage.os.replace

        def rename(source, destination):
            original(source, destination)
            raise OSError("simulated connection loss after successful rename")

        with mock.patch.object(storage.os, "replace", side_effect=rename) as replace:
            result = self.publish()
        self.assertEqual(replace.call_count, 1)
        self.assertTrue(result["reused"])
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assert_no_transfer_files()

    def test_exhausted_transfer_retains_source_and_never_publishes_partial(self):
        def broken(source, temporary, expected, size):
            temporary.write_bytes(b"partial")
            raise OSError("simulated share unavailable")

        with mock.patch.object(storage, "_copy_verified", side_effect=broken) as copy:
            with self.assertRaisesRegex(storage.TransferError, "Source retained at"):
                self.publish()
        self.assertEqual(copy.call_count, 3)
        self.assertFalse(self.destination.exists())
        self.assert_source_preserved()
        self.assert_no_transfer_files()

    def test_matching_published_file_skips_copy(self):
        self.destination.parent.mkdir()
        self.destination.write_bytes(self.payload)
        with mock.patch.object(storage, "_copy_verified") as copy:
            result = self.publish()
        copy.assert_not_called()
        self.assertTrue(result["reused"])

    def test_different_immutable_destination_is_not_overwritten(self):
        self.destination.parent.mkdir()
        self.destination.write_bytes(b"a different validated ticket")
        with self.assertRaises(storage.DestinationConflictError):
            self.publish()
        self.assertEqual(self.destination.read_bytes(), b"a different validated ticket")
        self.assert_source_preserved()

    def test_racing_destination_is_checked_again_under_lock(self):
        original = storage._copy_verified

        def competing(source, temporary, expected, size):
            original(source, temporary, expected, size)
            self.destination.write_bytes(b"competing immutable result")

        with mock.patch.object(storage, "_copy_verified", side_effect=competing):
            with self.assertRaises(storage.DestinationConflictError):
                self.publish()
        self.assertEqual(self.destination.read_bytes(), b"competing immutable result")
        self.assert_no_transfer_files()

    def test_corrupt_cache_replaced_only_after_verified_copy(self):
        self.destination.parent.mkdir()
        self.destination.write_bytes(b"corrupt-cache")
        original = storage._copy_verified

        def observe(source, temporary, expected, size):
            self.assertEqual(self.destination.read_bytes(), b"corrupt-cache")
            return original(source, temporary, expected, size)

        with mock.patch.object(storage, "_copy_verified", side_effect=observe):
            result = storage.fetch_file(self.source, self.destination, self.sha)
        self.assertFalse(result["reused"])
        self.assertEqual(self.destination.read_bytes(), self.payload)

    def test_failed_replacement_preserves_previous_destination(self):
        self.destination.parent.mkdir()
        self.destination.write_bytes(b"previous-valid-output")
        with mock.patch.object(storage.os, "replace", side_effect=OSError("share unavailable")):
            with self.assertRaises(storage.TransferError):
                self.publish(replace_existing=True)
        self.assertEqual(self.destination.read_bytes(), b"previous-valid-output")
        self.assert_source_preserved()

    def test_source_changed_since_validation_is_not_published(self):
        self.source.write_bytes(b"changed-after-validation")
        with self.assertRaises(storage.SourceIntegrityError):
            self.publish()
        self.assertFalse(self.destination.exists())
        self.assert_no_transfer_files()

    def test_flush_failure_does_not_publish_and_retains_previous_file(self):
        with mock.patch.object(storage.os, "fsync", side_effect=OSError("simulated disk full")):
            with self.assertRaises(storage.TransferError):
                self.publish()
        self.assertFalse(self.destination.exists())
        self.assert_source_preserved()
        self.assert_no_transfer_files()

    def test_smb_write_limit_and_partial_final_block(self):
        actual_open = Path.open
        writes = []

        class LimitedWriter:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def write(self, block):
                writes.append(len(block))
                if len(block) > 65536:
                    raise OSError(22, "Invalid argument")
                return self.stream.write(block)

            def __getattr__(self, name):
                return getattr(self.stream, name)

        def limited_open(path, mode="r", *args, **kwargs):
            stream = actual_open(path, mode, *args, **kwargs)
            return LimitedWriter(stream) if mode == "xb" else stream

        with mock.patch.object(Path, "open", limited_open):
            self.assertFalse(self.publish()["reused"])
        self.assertEqual(sum(writes), len(self.payload))
        self.assertLess(writes[-1], max(writes))
        self.assertEqual(self.destination.read_bytes(), self.payload)

    def test_error_names_failing_operation_and_preserves_original_cause(self):
        failure = OSError(22, "Invalid argument")
        with mock.patch.object(storage.os, "fsync", side_effect=failure):
            with self.assertRaisesRegex(storage.TransferError, "fsync temporary.*errno=22") as caught:
                self.publish(attempts=1)
        self.assertIs(caught.exception.__cause__, failure)
        self.assert_source_preserved()
        self.assertFalse(self.destination.exists())

    def test_retry_can_publish_retained_local_result_without_producer(self):
        with mock.patch.object(storage, "_copy_verified", side_effect=OSError("disconnected")):
            with self.assertRaises(storage.TransferError):
                self.publish(attempts=1)
        result = self.publish()
        self.assertFalse(result["reused"])
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assert_source_preserved()

    def test_fetch_retries_transient_source_metadata_failure(self):
        original = Path.stat
        failed = [False]

        def stat(path, *args, **kwargs):
            if path == self.source and not failed[0]:
                failed[0] = True
                raise OSError("simulated unavailable share during stat")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", stat):
            result = storage.fetch_file(self.source, self.destination, self.sha)
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(self.destination.read_bytes(), self.payload)

    def test_verified_local_cache_survives_unavailable_source(self):
        original = Path.stat
        self.destination.parent.mkdir()
        self.destination.write_bytes(self.payload)

        def stat(path, *args, **kwargs):
            if path == self.source:
                raise OSError("simulated unavailable share")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", stat):
            result = storage.fetch_file(self.source, self.destination, self.sha)
        self.assertTrue(result["reused"])
        self.assertEqual(result["bytes"], len(self.payload))

    def test_invalid_arguments_are_rejected(self):
        for attempts in [0, 6, -1, True, 1.5]:
            with self.assertRaises(ValueError):
                self.publish(attempts=attempts)
        with self.assertRaises(ValueError):
            storage.publish_file(self.source, self.source, self.sha)
        with self.assertRaises(ValueError):
            storage.publish_file(self.source, self.destination, "not-a-sha256")
        self.source.write_bytes(b"")
        with self.assertRaises(storage.TransferError):
            self.publish()

    def test_scope_is_stable_and_separates_context_without_path_injection(self):
        cache = self.root / "cache"
        scope = {"job": "job-1", "frame": 1, "task": "../bad/path", "profile": "GPU-a", "offset": 0}
        first = storage.local_directory(scope, cache)
        again = storage.local_directory(json.loads(json.dumps(scope)), cache)
        changed = storage.local_directory(dict(scope, offset=128), cache)
        self.assertEqual(first, again)
        self.assertNotEqual(first, changed)
        self.assertEqual(len(first.name), 64)
        self.assertTrue(first.is_dir())
        self.assertTrue(first.is_relative_to(cache.resolve()))
        self.assertEqual(list(cache.rglob(".write-*")), [])

    def test_unwritable_cache_candidate_falls_back_to_next_local_candidate(self):
        bad, good = self.root / "bad", self.root / "good"
        good.mkdir()
        with mock.patch.object(storage, "_cache_candidates", return_value=iter([bad, good])), \
                mock.patch.object(storage, "_writable_local", side_effect=[OSError("remote"), good]):
            directory = storage.local_directory({"job": "fallback"})
        self.assertTrue(directory.is_relative_to(good))

    def test_remote_only_cache_is_rejected(self):
        with mock.patch.object(storage, "_is_local", return_value=False):
            with self.assertRaisesRegex(storage.StorageError, "network filesystem"):
                storage.local_directory({"job": "remote"}, self.root / "remote")

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux mount paths")
    def test_linux_remote_mount_detection_uses_most_specific_mount(self):
        mounts = "\n".join([
            "21 1 8:1 / / rw - ext4 /dev/sda1 rw",
            "22 21 0:30 / /mnt/render\\040farm rw - cifs //server/render rw",
            "23 22 8:2 / /mnt/render\\040farm/local rw - ext4 /dev/sdb1 rw",
        ])
        with mock.patch.object(storage.sys, "platform", "linux"), \
                mock.patch.object(Path, "read_text", return_value=mounts):
            self.assertFalse(storage._is_local("/mnt/render farm/cache"))
            self.assertTrue(storage._is_local("/mnt/render farm/local/cache"))
            self.assertTrue(storage._is_local("/tmp/node-render"))

    def test_windows_drive_probe_rejects_remote_and_accepts_fixed(self):
        class Function:
            def __init__(self, callback):
                self.callback = callback

            def __call__(self, *args):
                return self.callback(*args)

        def volume(path, target, capacity):
            target.value = "Z:\\"
            return True

        kernel = mock.Mock()
        kernel.GetVolumePathNameW = Function(volume)
        kernel.GetDriveTypeW = Function(lambda path: 4)
        with mock.patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
            self.assertFalse(storage._windows_local("Z:\\staging"))
            kernel.GetDriveTypeW = Function(lambda path: 3)
            self.assertTrue(storage._windows_local("C:\\Users\\用户\\staging"))


if __name__ == "__main__":
    unittest.main()
