import importlib.util
import multiprocessing
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "addon/node_render/runtime"
sys.path.insert(0, str(RUNTIME))
SPEC = importlib.util.spec_from_file_location("node_render_sequence_tests", RUNTIME / "sequence.py")
sequence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sequence)
WORKER_SPEC = importlib.util.spec_from_file_location("node_render_worker_sequence_tests", RUNTIME / "worker.py")
worker = importlib.util.module_from_spec(WORKER_SPEC)
WORKER_SPEC.loader.exec_module(worker)
from state import atomic_json, digest_file, read_json


def configuration(frames=None, nodes=2):
    return {"version": "0.4.5", "job_id": "animation-job", "scene": "Scene", "project_key": "project",
            "nodes": [{"id": f"node-{index}", "name": f"Computer {index}"} for index in range(nodes)],
            "samples": 64, "frame_plan": {"frames": frames or [1, 2, 3, 4]}}


class FakeScene:
    def __init__(self):
        self.frames = []
        self.frame_current = None

    def frame_set(self, frame):
        self.frames.append(frame)
        self.frame_current = frame


def write_frame(scene, cfg, root, history, identity, task_id, views=1):
    root = Path(root)
    frame = cfg["frame"]
    directory = root / ("frame_%06d" % frame)
    with sequence.session_guard(root, task_id, cfg["_session_token"], frame):
        previous = directory / "state.json"
        if previous.exists() and read_json(previous).get("complete"):
            return
        outputs = []
        for view in range(views):
            output = root / "frames" / ("frame_%06d_%d.png" % (frame, view))
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(f"rendered-frame={frame};view={view}".encode())
            outputs.append({"output": output.relative_to(root).as_posix(), "sha256": digest_file(output)})
        atomic_json(previous, {"job_id": cfg["job_id"], "frame": frame, "complete": True, "outputs": outputs})
        atomic_json(directory / "performance.json", {"status": "completed", "job_id": cfg["job_id"],
                    "frame": frame, "node_id": identity["id"], "node_name": identity["name"],
                    "render_seconds": 0.01, "outputs": outputs})


def process_session(directory, cfg, index, barrier):
    scene = FakeScene()
    first = True

    def callback(*args):
        nonlocal first
        if first:
            first = False
            barrier.wait(10)
        time.sleep(0.002 * (index + 1))
        write_frame(*args)

    identity = {"id": f"node-{index}", "name": f"Computer {index}"}
    sequence.render_sequence(scene, cfg, Path(directory), Path(directory) / "history",
                             identity, f"task-{index}", callback)


class SequenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.cfg = configuration()
        self.identity = {"id": "node-0", "name": "Computer 0"}

    def tearDown(self):
        self.temporary.cleanup()

    def local(self, cfg, task, token, frame):
        return dict(cfg, frame=frame, _session_token=token, _session_task_id=task)

    def complete(self, cfg, identity, task, token, claim):
        write_frame(FakeScene(), self.local(cfg, task, token, claim["frame"]), self.root, None, identity, task)
        sequence.complete_claim(cfg, self.root, identity, task, token, claim, 0.01)

    def test_regular_explicit_negative_and_stepped_plans(self):
        self.assertEqual(sequence.parse_frame_plan({"frame_plan": {"start": -3, "end": 5, "step": 2}}), [-3, -1, 1, 3, 5])
        self.assertEqual(sequence.parse_frame_plan({"frame_plan": {"frames": [5, 1, 1, -2]}}), [-2, 1, 5])
        for plan in ({"frames": []}, {"frames": [True]}, {"start": 2, "end": 1},
                     {"start": 0, "end": 10000}, {"start": 1, "end": 5, "step": 0},
                     {"frames": [1], "start": 1}, {"frames": [1048575]}):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                sequence.parse_frame_plan({"frame_plan": plan})

    def test_one_process_renders_multiple_frames_with_same_scene(self):
        scene, received = FakeScene(), []

        def callback(*args):
            received.append(id(args[0]))
            self.assertEqual(args[0].frame_current, args[1]["frame"])
            write_frame(*args)

        completed = sequence.render_sequence(scene, self.cfg, self.root, None, self.identity, "task-a", callback)
        self.assertEqual(completed, [1, 2, 3, 4])
        self.assertEqual(scene.frames, completed)
        self.assertEqual(received, [id(scene)] * 4)
        self.assertNotIn("_session_token", self.cfg)
        report = sequence.finish_sequence(self.cfg, self.root)
        self.assertEqual(report["completed_frames"], 4)
        self.assertEqual(report["nodes"][0]["frames"], 4)
        self.assertEqual(report["status"], "completed")

    def test_completed_session_resume_does_not_render_again(self):
        sequence.render_sequence(FakeScene(), self.cfg, self.root, None, self.identity, "task-a", write_frame)

        def unexpected(*args):
            self.fail("A completed frame was rendered again")

        completed = sequence.render_sequence(FakeScene(), self.cfg, self.root, None, self.identity, "task-a", unexpected)
        self.assertEqual(completed, [])
        report = sequence.finish_sequence(self.cfg, self.root)
        self.assertEqual(report["sessions"][0]["attempts"], 2)

    def test_retry_keeps_its_frame_and_fences_old_process(self):
        old = sequence.begin_session(self.cfg, self.root, self.identity, "task-a")
        original = sequence.claim_next(self.cfg, self.root, self.identity, "task-a", old)
        other = {"id": "node-1", "name": "Computer 1"}
        new = sequence.begin_session(self.cfg, self.root, other, "task-a")
        retry = sequence.claim_next(self.cfg, self.root, other, "task-a", new)
        self.assertEqual(retry["frame"], original["frame"])
        self.assertEqual(retry["attempts"], 2)
        self.assertEqual(retry["node_id"], "node-1")
        with self.assertRaises(RuntimeError):
            sequence.claim_next(self.cfg, self.root, self.identity, "task-a", old)
        with self.assertRaises(RuntimeError):
            with sequence.session_guard(self.root, "task-a", old, original["frame"]):
                self.fail("Superseded process acquired publication permission")
        with self.assertRaises(RuntimeError):
            write_frame(FakeScene(), self.local(self.cfg, "task-a", old, original["frame"]), self.root, None, self.identity, "task-a")
        self.assertFalse((self.root / "frames").exists())
        self.complete(self.cfg, other, "task-a", new, retry)

    def test_active_frames_are_not_stolen_by_other_tasks(self):
        cfg = configuration([1, 2, 3])
        first = sequence.begin_session(cfg, self.root, self.identity, "task-a")
        held = sequence.claim_next(cfg, self.root, self.identity, "task-a", first)
        other = {"id": "node-1", "name": "Computer 1"}
        second = sequence.begin_session(cfg, self.root, other, "task-b")
        for expected in [2, 3]:
            claim = sequence.claim_next(cfg, self.root, other, "task-b", second)
            self.assertEqual(claim["frame"], expected)
            self.complete(cfg, other, "task-b", second, claim)
        self.assertIsNone(sequence.claim_next(cfg, self.root, other, "task-b", second))
        with self.assertRaises(RuntimeError):
            sequence.finish_sequence(cfg, self.root)
        retry = sequence.begin_session(cfg, self.root, other, "task-a")
        recovered = sequence.claim_next(cfg, self.root, other, "task-a", retry)
        self.assertEqual(recovered["frame"], held["frame"])
        self.complete(cfg, other, "task-a", retry, recovered)
        self.assertEqual(sequence.finish_sequence(cfg, self.root)["completed_frames"], 3)

    def test_worker_rejects_superseded_session_before_rendering(self):
        old = sequence.begin_session(self.cfg, self.root, self.identity, "task-a")
        claim = sequence.claim_next(self.cfg, self.root, self.identity, "task-a", old)
        sequence.begin_session(self.cfg, self.root, self.identity, "task-a")
        local = self.local(self.cfg, "task-a", old, claim["frame"])
        with patch.object(worker, "_context", return_value=({}, {})), patch.object(worker, "_whole_frame") as render:
            with self.assertRaises(RuntimeError):
                worker.render_frame(FakeScene(), local, self.root, None, self.identity, "task-a")
            render.assert_not_called()

    def test_worker_rejects_superseded_session_before_publishing(self):
        old = sequence.begin_session(self.cfg, self.root, self.identity, "task-a")
        claim = sequence.claim_next(self.cfg, self.root, self.identity, "task-a", old)
        local = self.local(self.cfg, "task-a", old, claim["frame"])

        def superseded_during_render(*args, **kwargs):
            new = sequence.begin_session(self.cfg, self.root, self.identity, "task-a")
            sequence.claim_next(self.cfg, self.root, self.identity, "task-a", new)
            return {"file": "unpublished.png", "seconds": 1}

        with patch.object(worker, "_context", return_value=({}, {})), \
             patch.object(worker, "_remember_profile"), \
             patch.object(worker, "_render_key", return_value="fixed-render-key"), \
             patch.object(worker, "_whole_frame", side_effect=superseded_during_render), \
             patch.object(worker, "_publish_whole") as publish:
            with self.assertRaises(RuntimeError):
                worker.render_frame(FakeScene(), local, self.root, None, self.identity, "task-a")
            publish.assert_not_called()
        self.assertFalse((self.root / "frames").exists())

    def test_failure_after_output_can_resume_existing_frame(self):
        writes = []

        def fail_after_publish(*args):
            write_frame(*args)
            writes.append(args[1]["frame"])
            raise RuntimeError("worker disappeared after publishing")

        with self.assertRaises(RuntimeError):
            sequence.render_sequence(FakeScene(), self.cfg, self.root, None, self.identity, "task-a", fail_after_publish)
        recovered = sequence.render_sequence(FakeScene(), self.cfg, self.root, None,
                                             {"id": "node-1", "name": "Computer 1"}, "task-a", write_frame)
        self.assertEqual(recovered, [1, 2, 3, 4])
        report = sequence.finish_sequence(self.cfg, self.root)
        self.assertEqual(report["frames"][0]["attempts"], 2)
        self.assertEqual(report["frames"][0]["rendered_node_id"], "node-0")

    def test_summary_requires_all_frames_and_unmodified_outputs(self):
        sequence.render_sequence(FakeScene(), self.cfg, self.root, None, self.identity, "task-a", write_frame)
        report = sequence.finish_sequence(self.cfg, self.root)
        output = self.root / report["frames"][0]["outputs"][0]["output"]
        output.write_bytes(b"corrupted output")
        with self.assertRaises(RuntimeError):
            sequence.finish_sequence(self.cfg, self.root)
        output.unlink()
        with self.assertRaises(RuntimeError):
            sequence.finish_sequence(self.cfg, self.root)

    def test_multiple_views_are_all_verified(self):
        def callback(*args):
            write_frame(*args, views=2)

        sequence.render_sequence(FakeScene(), self.cfg, self.root, None, self.identity, "task-a", callback)
        report = sequence.finish_sequence(self.cfg, self.root)
        self.assertTrue(all(len(frame["outputs"]) == 2 for frame in report["frames"]))
        (self.root / report["frames"][0]["outputs"][1]["output"]).unlink()
        with self.assertRaises(RuntimeError):
            sequence.finish_sequence(self.cfg, self.root)

    def test_mutable_queue_stays_small_for_ten_thousand_frames(self):
        cfg = configuration(list(range(10000)), nodes=32)
        sequence.begin_session(cfg, self.root, self.identity, "task-a")
        state = read_json(self.root / "sequence/state.json")
        self.assertEqual(len(state["completed_bits"]), 2500)
        self.assertLess((self.root / "sequence/state.json").stat().st_size, 10000)
        self.assertNotIn("frames", state)

    def test_foreign_config_or_extra_session_cannot_reuse_queue(self):
        sequence.begin_session(self.cfg, self.root, self.identity, "task-a")
        with self.assertRaises(RuntimeError):
            sequence.begin_session(dict(self.cfg, project_key="different"), self.root, self.identity, "task-a")
        sequence.begin_session(self.cfg, self.root, self.identity, "task-b")
        with self.assertRaises(RuntimeError):
            sequence.begin_session(self.cfg, self.root, self.identity, "task-c")

    def test_concurrent_processes_complete_each_frame_once(self):
        context = multiprocessing.get_context("spawn")
        cfg = configuration(list(range(1, 33)), nodes=4)
        barrier = context.Barrier(4)
        processes = [context.Process(target=process_session, args=(str(self.root), cfg, index, barrier))
                     for index in range(4)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(20)
            self.assertEqual(process.exitcode, 0)
        report = sequence.finish_sequence(cfg, self.root)
        self.assertEqual([frame["frame"] for frame in report["frames"]], list(range(1, 33)))
        self.assertEqual(sum(node["frames"] for node in report["nodes"]), 32)
        self.assertEqual(len(report["nodes"]), 4)
        self.assertEqual(len(list((self.root / "sequence/completed").glob("*.json"))), 32)


if __name__ == "__main__":
    unittest.main()
