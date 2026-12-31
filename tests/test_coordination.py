import importlib.util
import multiprocessing
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "addon/node_render/runtime"
SPEC = importlib.util.spec_from_file_location("node_render_coordination", RUNTIME / "worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


def context(node):
    return worker.history_context({"scene_key": "scene", "settings_key": "settings",
        "camera_key": "camera", "pixels": 10000, "frame": 1, "features": {}},
        "project", node, "profile-" + node, 0)


def history():
    records = []
    for node, seconds in (("node-a", 100), ("node-b", 25)):
        records.append(dict(context(node), event_id=node, job_id="previous", phase="production",
            samples=200, timestamp=time.time(), timing_version=2, timing_source="cycles-exr",
            sampling_seconds=seconds, render_call_seconds=seconds + 3, io_seconds=.1,
            call_state="cold", quantization_seconds=.01))
    return records


def config(timeout=2):
    return {"job_id": "test-job", "frame": 1, "project_key": "project", "samples": 800,
            "nodes": [{"id": "node-a", "name": "A"}, {"id": "node-b", "name": "B"}],
            "learning_mode": "AUTO", "readiness_timeout": timeout}


def register_process(directory, cfg, node, delay, records, errors):
    try:
        time.sleep(delay)
        task_id = "task-" + node
        initial = {"schema": 2, "job_id": cfg["job_id"], "frame": 1,
                   "config_hash": "fixed", "render_key": "render", "slot_count": 2, "plan": None}
        ticket, unused = worker.claim_slot(directory, task_id, node, ["node-a", "node-b"], initial)
        scene = SimpleNamespace(cycles=SimpleNamespace(samples=800))
        with patch.object(worker, "inspect_scene", return_value={"supported": True, "reasons": []}):
            worker._register_plan(directory, scene, cfg, context(node), records, ticket["slot"],
                                  task_id, ticket["token"], "render")
    except Exception as error:
        errors.put(repr(error))


class CoordinationTests(unittest.TestCase):
    def run_registration(self, directory, cfg, delays, records):
        mp = multiprocessing.get_context("spawn")
        errors = mp.Queue()
        processes = [mp.Process(target=register_process, args=(str(directory), cfg, node, delay, records, errors))
                     for node, delay in delays]
        for process in processes:
            process.start()
        for process in processes:
            process.join(8)
            if process.is_alive():
                process.terminate()
                process.join()
                self.fail("Readiness barrier failed to terminate")
            self.assertEqual(process.exitcode, 0)
        self.assertTrue(errors.empty(), "Child process reported a coordination error")
        return worker.read_json(Path(directory) / "state.json")

    def test_late_ready_node_preserves_valid_history_and_actual_node_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            records = history()
            state = self.run_registration(directory, config(), [("node-a", 0), ("node-b", .3)], records)
            plan = state["plan"]
            self.assertEqual(plan["source"], "history")
            self.assertIsNone(plan["calibration"])
            self.assertTrue(plan["readiness_complete"])
            self.assertEqual([item["length"] for item in plan["allocation"]], [160, 640])
            preview = worker.decide_plan(records, [{"context": context(node), "verified": False}
                                                  for node in ("node-a", "node-b")], 800)
            self.assertEqual([x["length"] for x in preview["allocation"]],
                             [x["length"] for x in plan["allocation"]])

    def test_missing_node_has_zero_share_and_late_arrival_does_not_replan(self):
        with tempfile.TemporaryDirectory() as directory:
            state = self.run_registration(directory, config(.1), [("node-b", 0), ("node-a", .6)], history())
            self.assertEqual(state["plan"]["active_slots"], [1])
            self.assertFalse(state["plan"]["readiness_complete"])
            self.assertEqual([item["length"] for item in state["plan"]["allocation"]], [0, 800])
            self.assertEqual(state["plan"]["allocation"][1]["offset"], 0)
            self.assertEqual(len(state["registrations"]), 2)

    def test_new_pool_reserves_one_reusable_pilot_per_node(self):
        with tempfile.TemporaryDirectory() as directory:
            state = self.run_registration(directory, config(), [("node-a", 0), ("node-b", .1)], [])
            plan = state["plan"]
            self.assertEqual(plan["source"], "calibration")
            self.assertEqual(plan["calibration"]["samples_per_node"], 50)
            self.assertEqual(plan["calibration"]["reserved"], 100)
            self.assertIsNone(plan["allocation"])

    def test_retry_preserves_completed_checkpoint_and_fences_old_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            initial = {"job_id": "j", "frame": 1, "config_hash": "c", "slot_count": 1}
            old, unused = worker.claim_slot(directory, "task", "node-a", ["node-a"], initial)
            part = {"offset": 0, "length": 16, "file": "immutable.exr", "sha256": "hash"}
            worker.checkpoint_ticket(directory, "task", old["token"], "pilot", part)
            retry, unused = worker.claim_slot(directory, "task", "node-b", ["node-a"], initial)
            self.assertEqual(retry["checkpoints"]["pilot"], part)
            with self.assertRaisesRegex(RuntimeError, "newer retry"):
                worker.checkpoint_ticket(directory, "task", old["token"], "production", part)
            with self.assertRaisesRegex(RuntimeError, "cannot be replaced"):
                worker.checkpoint_ticket(directory, "task", retry["token"], "pilot", dict(part, length=17))

    def test_checkpoint_reuse_validates_bytes_and_does_not_render_again(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            saved = root / "existing.exr"
            saved.write_bytes(b"already-rendered")
            part = {"file": saved.name, "sha256": worker.digest_file(saved), "offset": 0, "length": 16}
            args = (None, {"samples": 128}, root, root, root, {"pilot": part}, "task", "token",
                    "pilot", 0, 16, [10, 10], {}, {}, "cold")
            with patch.object(worker.exr, "inspect", return_value={}), patch.object(worker, "_subset") as render:
                self.assertEqual(worker._part(*args), part)
                render.assert_not_called()
                saved.write_bytes(b"corrupt")
                with self.assertRaisesRegex(RuntimeError, "content hash"):
                    worker._part(*args)

    def test_hardware_profile_excludes_enabled_devices_from_inactive_backends(self):
        cuda = SimpleNamespace(id="cuda", name="CUDA GPU", type="CUDA", use=True)
        optix = SimpleNamespace(id="optix", name="OptiX GPU", type="OPTIX", use=True)
        cpu = SimpleNamespace(id="cpu", name="CPU", type="CPU", use=False)
        preferences = SimpleNamespace(compute_device_type="OPTIX", refresh_devices=lambda: None,
            devices=[cuda, optix, cpu], get_devices_for_type=lambda backend: [optix, cpu])
        bpy = SimpleNamespace(app=SimpleNamespace(version=(4, 4, 3), build_hash=b"build"),
            context=SimpleNamespace(preferences=SimpleNamespace(addons={"cycles": SimpleNamespace(preferences=preferences)})))
        scene = SimpleNamespace(cycles=SimpleNamespace(device="GPU"),
                                render=SimpleNamespace(threads_mode="AUTO", threads=8))
        with patch.dict("sys.modules", {"bpy": bpy}):
            profile, key = worker.hardware_profile(scene)
            self.assertEqual([item["id"] for item in profile["devices"]], ["optix"])
            self.assertFalse(cpu.use)
            cuda.use = False
            self.assertEqual(worker.hardware_profile(scene)[1], key)
            cpu.use = True
            self.assertNotEqual(worker.hardware_profile(scene)[1], key)


if __name__ == "__main__":
    unittest.main()
