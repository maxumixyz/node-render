import importlib.util
from contextlib import ExitStack
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("node_render_runtime_review", ROOT / "addon/node_render/runtime/worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class CompletedFrameReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cfg = {"version": "0.4.5", "job_id": "job-a", "project_key": "project",
                    "frame": 1, "samples": 128, "scene": "Scene"}
        self.identity = {"id": "node-a", "name": "Original computer"}
        self.scene = SimpleNamespace(frame_current=1, cycles=SimpleNamespace(samples=128))
        self.directory = self.root / "frame_000001"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(worker, "_context", return_value=({}, {"backend": "CPU"})))
        self.stack.enter_context(patch.object(worker, "_remember_profile"))
        self.render_key = self.stack.enter_context(patch.object(worker, "_render_key", return_value="render-a"))
        self.stack.enter_context(patch.object(worker, "inspect_scene", return_value={"reasons": []}))
        self.stack.enter_context(patch.object(worker, "_whole_timing_is_exact", return_value=False))
        self.render = self.stack.enter_context(patch.object(worker, "_whole_frame", side_effect=self.native_render))

    def native_render(self, scene, root, attempt, **kwargs):
        output = attempt / "final.png"
        output.write_bytes(b"validated-rendered-pixels")
        return {"file": output.relative_to(root).as_posix(), "sha256": worker.digest_file(output),
                "seconds": 2.5}

    def run_frame(self, cfg=None, identity=None):
        worker.render_frame(self.scene, cfg or self.cfg, self.root, self.root / "history",
                            identity or self.identity, "task-a")

    def test_matching_complete_frame_reuses_image_and_ignores_private_session_metadata(self):
        self.run_frame()
        original = worker.read_json(self.directory / "state.json")
        self.run_frame(dict(self.cfg, _transient_metadata="changed"))
        self.assertEqual(self.render.call_count, 1)
        self.assertEqual(worker.read_json(self.directory / "state.json")["outputs"], original["outputs"])

    def test_complete_frame_rejects_another_job_before_cache_reuse(self):
        self.run_frame()
        with self.assertRaises(RuntimeError):
            self.run_frame(dict(self.cfg, job_id="job-b"))
        self.assertEqual(self.render.call_count, 1)

    def test_complete_frame_rejects_changed_configuration_before_cache_reuse(self):
        self.run_frame()
        with self.assertRaises(RuntimeError):
            self.run_frame(dict(self.cfg, samples=256))
        self.assertEqual(self.render.call_count, 1)

    def test_complete_frame_rejects_changed_scene_before_cache_reuse(self):
        self.run_frame()
        self.render_key.return_value = "changed-material-or-camera"
        with self.assertRaises(RuntimeError):
            self.run_frame()
        self.assertEqual(self.render.call_count, 1)

    def test_complete_frame_rejects_mismatched_frame_state(self):
        self.run_frame()
        with worker.transaction(self.directory) as state:
            state["frame"] = 2
        with self.assertRaises(RuntimeError):
            self.run_frame()
        self.assertEqual(self.render.call_count, 1)

    def test_complete_frame_rebuilds_missing_report_with_original_producer(self):
        self.run_frame()
        report = worker.read_json(self.directory / "performance.json")
        (self.directory / "performance.json").unlink()
        (self.root / "report.json").unlink(missing_ok=True)
        (self.root / "report.html").unlink(missing_ok=True)
        self.run_frame(identity={"id": "node-b", "name": "Recovery computer"})
        self.assertEqual(self.render.call_count, 1)
        recovered = worker.read_json(self.directory / "performance.json")
        self.assertEqual(recovered["node_id"], report["node_id"])
        self.assertEqual(recovered["render_seconds"], report["render_seconds"])
        self.assertTrue((self.root / "report.html").is_file())

    def test_empty_output_manifest_is_not_a_completed_image(self):
        self.assertFalse(worker._published_valid(self.root, {"outputs": []}))

    def test_corrupt_published_image_is_rendered_again(self):
        self.run_frame()
        state = worker.read_json(self.directory / "state.json")
        (self.root / state["outputs"][0]["output"]).write_bytes(b"corrupt")
        self.run_frame()
        self.assertEqual(self.render.call_count, 2)
        self.assertTrue(worker._published_valid(self.root, worker.read_json(self.directory / "state.json")))


class CalibrationRecoveryReviewTests(unittest.TestCase):
    def test_reused_pilot_never_assigns_original_hardware_speed_to_replacement(self):
        for same_node, replacement_rate in ((False, .1), (True, None)):
            with self.subTest(same_node=same_node, replacement_rate=replacement_rate), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                replacement = "node-a" if same_node else "node-c"
                cfg = {"job_id": "job", "frame": 1, "samples": 800,
                       "nodes": [{"id": node} for node in ("node-a", "node-b", "node-c")],
                       "calibration_timeout": 0}
                other_model = {"node_id": "node-b", "seconds_per_sample": .05,
                               "overhead_seconds": 3, "confidence": .8, "cache_hit": True}
                replacement_model = {"node_id": replacement, "seconds_per_sample": replacement_rate,
                                     "overhead_seconds": 3 if replacement_rate else 0,
                                     "confidence": .8 if replacement_rate else 0,
                                     "cache_hit": replacement_rate is not None}
                plan = {"active_slots": [0, 1], "calibration_slots": [0], "allocation": None,
                        "calibration": {"samples_per_node": 50, "reserved": 50},
                        "estimates": [dict(replacement_model, node_id="node-a"), other_model]}
                state = {"tickets": {"task-a": {"token": "new-attempt"}}, "plan": plan,
                         "registrations": {
                             "0": {"node_id": replacement, "profile_key": "new-profile", "estimate": replacement_model},
                             "1": {"node_id": "node-b", "profile_key": "b-profile", "estimate": other_model}}}
                worker.atomic_json(root / "state.json", state)
                recovered_pilot = {"producer_id": "node-a", "history_context": {"profile_key": "old-profile"},
                                   "offset": 0, "length": 50, "seconds": 103,
                                   "sampling_seconds": 100, "timing_source": "cycles-exr"}
                result = worker._calibrated_allocation(root, cfg, 0, "new-attempt", "task-a",
                                                      recovered_pilot, {"id": replacement})
                model = result["calibration_estimates"][0]
                self.assertEqual(model["node_id"], replacement)
                self.assertEqual(model["seconds_per_sample"], replacement_rate)
                self.assertNotEqual(model["seconds_per_sample"], 2.0)
                active = [item for item in result["allocation"] if item["length"]]
                self.assertEqual(active[0]["offset"], 50)
                self.assertEqual(sum(item["length"] for item in active) + 50, 800)
                self.assertEqual(active[-1]["offset"] + active[-1]["length"], 800)


class ReportCompletionReviewTests(unittest.TestCase):
    def test_recovered_intervals_keep_original_producer_and_hardware_in_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original_profile = {"backend": "OPTIX", "devices": [{"name": "Original GPU"}]}
            recovery_profile = {"backend": "CPU", "devices": [{"name": "Recovery CPU"}]}
            pilot = {"producer_id": "node-a", "producer_name": "Original computer",
                     "producer_profile": original_profile, "history_context": {"profile_key": "profile-a"},
                     "length": 50, "sampling_seconds": 10, "seconds": 12,
                     "save_seconds": .2, "validation_seconds": .1}
            production = {"producer_id": "node-b", "producer_name": "Recovery computer",
                          "producer_profile": recovery_profile, "history_context": {"profile_key": "profile-b"},
                          "length": 750, "sampling_seconds": 30, "seconds": 31,
                          "save_seconds": .2, "validation_seconds": .1}
            receipt = {"node_id": "node-b", "node_name": "Recovery computer", "profile_key": "profile-b",
                       "profile": recovery_profile, "parts": [pilot, production], "attempts": 2}
            worker.write_report(root, {"job_id": "job", "mode": "samples", "status": "completed",
                                       "requested_samples": 800, "contributed_samples": 800,
                                       "nodes": [receipt], "outputs": []})
            saved = worker.read_json(root / "report.json")
            contributors = {node["node_id"]: node for node in saved["contributors"]}
            self.assertEqual(set(contributors), {"node-a", "node-b"})
            self.assertEqual(sum(part["length"] for part in contributors["node-a"]["parts"]), 50)
            self.assertEqual(sum(part["length"] for part in contributors["node-b"]["parts"]), 750)
            self.assertEqual(contributors["node-a"]["profile"], original_profile)
            self.assertEqual(contributors["node-b"]["profile"], recovery_profile)
            report = (root / "report.html").read_text(encoding="utf-8")
            table = report.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
            self.assertIn("Original computer", table)
            self.assertIn("Recovery computer", table)
            self.assertIn("50 (6.2%)", table)
            self.assertIn("750 (93.8%)", table)

    def test_job_report_remains_running_until_all_expected_frames_are_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = {"job_id": "job", "frame_count": 2}
            frame = {"job_id": "job", "status": "completed", "frame": 1, "mode": "whole",
                     "nodes": [], "outputs": [], "completed_at": time.time()}
            worker.atomic_json(root / "frame_000001/performance.json", frame)
            worker.refresh_job_report(root, cfg)
            report = worker.read_json(root / "report.json")
            self.assertEqual(report["status"], "running")
            self.assertEqual(report["requested_frames"], 2)
            self.assertEqual(report["completed_frames"], 1)
            worker.atomic_json(root / "frame_000002/performance.json", dict(frame, frame=2))
            worker.refresh_job_report(root, cfg)
            self.assertEqual(worker.read_json(root / "report.json")["status"], "completed")


if __name__ == "__main__":
    unittest.main()
