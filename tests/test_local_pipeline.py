from contextlib import ExitStack
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("node_render_local_pipeline", ROOT / "addon/node_render/runtime/worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class LocalPipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "share" / "job"
        self.directory = self.root / "frame_000001"
        self.cache = self.base / "local-cache"
        self.cfg = {"version": worker.VERSION, "job_id": "job-a", "project_key": "project-a",
                    "frame": 1, "samples": 32, "scene": "Scene"}
        self.identity = {"id": "worker-a", "name": "Original worker"}
        self.context = {"profile_key": "hardware-a", "node_id": "worker-a"}
        self.scene = SimpleNamespace(cycles=SimpleNamespace(), render=SimpleNamespace())
        self.render = Mock(return_value={"FINISHED"})
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(sys.modules, {"bpy": SimpleNamespace(ops=SimpleNamespace(
            render=SimpleNamespace(render=self.render)))}))
        original_local = worker.storage.local_directory
        self.stack.enter_context(patch.object(worker.storage, "local_directory",
                                             side_effect=lambda scope: original_local(scope, self.cache)))
        self.stack.enter_context(patch.object(worker.storage.time, "sleep"))
        self.save = self.stack.enter_context(patch.object(worker.image_io, "save_result", side_effect=self.save_result))

    def save_result(self, scene, path, validator):
        Path(path).write_bytes(b"validated-render-result")
        return {"metadata": {}, "save_attempts": 1, "save_seconds": 1.25, "validation_seconds": .25}

    def claim(self):
        initial = {"schema": 2, "job_id": self.cfg["job_id"], "frame": 1,
                   "config_hash": worker.digest_json(self.cfg), "slot_count": 1, "render_key": "render-a"}
        ticket, finished = worker.claim_slot(self.directory, "task-a", self.identity["id"],
                                            [self.identity["id"]], initial)
        self.assertFalse(finished)
        attempt = self.directory / "attempts" / ticket["token"]
        attempt.mkdir(parents=True)
        return ticket, attempt

    def part(self, ticket, attempt, **kwargs):
        return worker._part(self.scene, self.cfg, self.root, self.directory, attempt,
                            ticket.get("checkpoints", {}), "task-a", ticket["token"],
                            "production", 0, 32, [80, 64], self.context, self.identity, "cold", **kwargs)

    def test_transfer_exhaustion_keeps_local_manifest_and_never_checkpoints(self):
        ticket, attempt = self.claim()
        with patch.object(worker.storage, "_copy_verified", side_effect=OSError("share disconnected")):
            with self.assertRaises(worker.storage.TransferError):
                self.part(ticket, attempt)
        state = worker.read_json(self.directory / "state.json")
        self.assertFalse(state["tickets"]["task-a"].get("checkpoints"))
        self.assertFalse(state["tickets"]["task-a"].get("complete"))
        manifests = list(self.cache.rglob("result.json"))
        self.assertEqual(len(manifests), 1)
        manifest = worker.read_json(manifests[0])
        self.assertEqual(manifest["part"]["sha256"], worker.digest_file(manifests[0].parent / "samples.exr"))
        self.assertEqual(self.render.call_count, 1)
        self.assertEqual(self.save.call_count, 1)

    def test_retry_reuses_validated_samples_and_preserves_original_measurements(self):
        ticket, attempt = self.claim()
        with patch.object(worker.storage, "_copy_verified", side_effect=OSError("share disconnected")):
            with self.assertRaises(worker.storage.TransferError):
                self.part(ticket, attempt, cold_setup=3.25)
        local_manifest = next(self.cache.rglob("result.json"))
        original = worker.read_json(local_manifest)["part"]
        retry, second_attempt = self.claim()
        part = self.part(retry, second_attempt, cold_setup=91)
        self.assertTrue(part["reused_local_result"])
        self.assertEqual(self.render.call_count, 1)
        self.assertEqual(self.save.call_count, 1)
        for field in ("seconds", "save_seconds", "validation_seconds", "producer_id", "completed_at", "cold_setup_seconds"):
            self.assertEqual(part[field], original[field])
        self.assertEqual(worker.digest_file(self.root / part["file"]), part["sha256"])
        state = worker.read_json(self.directory / "state.json")
        self.assertEqual(state["tickets"]["task-a"]["checkpoints"]["production"], part)
        self.assertFalse(local_manifest.exists())

    def test_checkpoint_fencing_failure_keeps_result_for_the_current_retry(self):
        ticket, attempt = self.claim()
        with patch.object(worker, "checkpoint_ticket", side_effect=RuntimeError("newer retry owns task")):
            with self.assertRaisesRegex(RuntimeError, "newer retry"):
                self.part(ticket, attempt)
        manifest = next(self.cache.rglob("result.json"))
        self.assertTrue(manifest.is_file())
        retry, second_attempt = self.claim()
        part = self.part(retry, second_attempt)
        self.assertTrue(part["reused_local_result"])
        self.assertEqual(self.render.call_count, 1)
        self.assertFalse(manifest.exists())

    def test_corrupt_local_cache_cannot_be_reused(self):
        ticket, attempt = self.claim()
        with patch.object(worker.storage, "_copy_verified", side_effect=OSError("share disconnected")):
            with self.assertRaises(worker.storage.TransferError):
                self.part(ticket, attempt)
        manifest = next(self.cache.rglob("result.json"))
        (manifest.parent / "samples.exr").write_bytes(b"corrupted-retained-output")
        retry, second_attempt = self.claim()
        part = self.part(retry, second_attempt)
        self.assertFalse(part["reused_local_result"])
        self.assertEqual(self.render.call_count, 2)
        self.assertEqual(self.save.call_count, 2)

    def test_profile_node_job_scene_and_interval_scopes_are_distinct(self):
        base = worker._cache_scope(self.cfg, self.identity, "task-a", self.context, "render-a", "samples")
        variants = [
            worker._cache_scope(dict(self.cfg, job_id="job-b"), self.identity, "task-a", self.context, "render-a", "samples"),
            worker._cache_scope(self.cfg, dict(self.identity, id="worker-b"), "task-a", self.context, "render-a", "samples"),
            worker._cache_scope(self.cfg, self.identity, "task-a", dict(self.context, profile_key="hardware-b"), "render-a", "samples"),
            worker._cache_scope(self.cfg, self.identity, "task-a", self.context, "render-b", "samples"),
            worker._cache_scope(dict(self.cfg, samples=64), self.identity, "task-a", self.context, "render-a", "samples"),
            worker._cache_scope(self.cfg, self.identity, "task-b", self.context, "render-a", "samples"),
            worker._cache_scope(dict(self.cfg, frame=2), self.identity, "task-a", self.context, "render-a", "samples"),
        ]
        self.assertEqual(len({worker.digest_json(item) for item in [base] + variants}), 8)
        transient = worker._cache_scope(dict(self.cfg, _session_token="new-session"), self.identity,
                                        "task-a", self.context, "render-a", "samples")
        self.assertEqual(base, transient)

    def test_manifest_cannot_reference_files_outside_its_scope(self):
        local = worker.storage.local_directory({"scope": "test"})
        foreign = self.base / "outside.exr"
        foreign.write_bytes(b"foreign data")
        scope = {"scope": "test"}
        worker.atomic_json(local / "result.json", {"scope": scope, "file": str(foreign),
                                                   "sha256": worker.digest_file(foreign)})
        record = worker._cached_record(local, scope, lambda item: [(item["file"], item["sha256"])])
        self.assertIsNone(record)
        self.assertFalse((local / "result.json").exists())
        self.assertEqual(foreign.read_bytes(), b"foreign data")


if __name__ == "__main__":
    unittest.main()
