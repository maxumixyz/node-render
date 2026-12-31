import multiprocessing
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon/node_render/runtime"))
from state import claim_slot, commit_ticket, committed_receipts, read_json, transaction
from exr import validate_intervals


def concurrent_claim(directory, index):
    initial = {"job_id": "job", "frame": 1, "config_hash": "same", "slot_count": 8}
    claim_slot(directory, "task-" + str(index), "node-" + str(index),
               ["node-" + str(i) for i in range(8)], initial)


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.initial = {"job_id": "job", "frame": 1, "config_hash": "same", "slot_count": 2}

    def tearDown(self):
        self.temporary.cleanup()

    def claim(self, task, node):
        return claim_slot(self.directory, task, node, ["node-a", "node-b"], self.initial)

    def test_concurrent_processes_get_unique_preferred_slots(self):
        context = multiprocessing.get_context("spawn")
        processes = [context.Process(target=concurrent_claim, args=(str(self.directory), i)) for i in range(8)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(10)
            self.assertEqual(process.exitcode, 0)
        state = read_json(self.directory / "state.json")
        self.assertEqual(sorted(item["slot"] for item in state["tickets"].values()), list(range(8)))

    def test_retry_keeps_interval_on_different_worker_and_fences_old_attempt(self):
        old, _ = self.claim("task-a", "node-a")
        new, _ = self.claim("task-a", "node-b")
        self.assertEqual(old["slot"], new["slot"])
        self.assertNotEqual(old["token"], new["token"])
        with self.assertRaises(RuntimeError):
            commit_ticket(self.directory, "task-a", old["token"], {})
        receipt = {"slot": 0, "parts": []}
        commit_ticket(self.directory, "task-a", new["token"], receipt)
        complete, reused = self.claim("task-a", "node-a")
        self.assertTrue(reused)
        self.assertEqual(complete["receipt"], receipt)

    def test_new_ticket_can_take_unassigned_slot_without_original_worker(self):
        first, _ = self.claim("task-a", "node-a")
        commit_ticket(self.directory, "task-a", first["token"], {"slot": 0, "parts": []})
        second, _ = self.claim("task-b", "node-a")
        self.assertEqual(second["slot"], 1)
        commit_ticket(self.directory, "task-b", second["token"], {"slot": 1, "parts": []})
        _, receipts = committed_receipts(self.directory)
        self.assertEqual([receipt["slot"] for receipt in receipts], [0, 1])

    def test_unfinished_or_foreign_submission_rejected(self):
        self.claim("task-a", "node-a")
        with self.assertRaises(RuntimeError):
            committed_receipts(self.directory)
        changed = dict(self.initial, job_id="another")
        with self.assertRaises(RuntimeError):
            claim_slot(self.directory, "task-b", "node-b", ["node-a", "node-b"], changed)

    def test_failed_transaction_does_not_commit_partial_mutation(self):
        self.claim("task-a", "node-a")
        before = read_json(self.directory / "state.json")
        with self.assertRaises(ValueError):
            with transaction(self.directory) as state:
                state["unexpected"] = True
                raise ValueError("interrupted update")
        self.assertEqual(read_json(self.directory / "state.json"), before)

    def test_sample_coverage_rejects_duplicate_or_missing_contributions(self):
        validate_intervals([{"offset": 3, "length": 7}, {"offset": 0, "length": 3}], 10)
        for parts in ([{"offset": 0, "length": 5}, {"offset": 0, "length": 5}],
                      [{"offset": 0, "length": 4}, {"offset": 5, "length": 5}],
                      [{"offset": 0, "length": 9}]):
            with self.assertRaises(ValueError):
                validate_intervals(parts, 10)


if __name__ == "__main__":
    unittest.main()
