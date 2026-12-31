import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("node_render_worker_contracts", ROOT / "addon/node_render/runtime/worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class WholeFrameTimingTests(unittest.TestCase):
    def scene(self, **changes):
        settings = dict(use_adaptive_sampling=False, time_limit=0, use_sample_subset=False, use_layer_samples="USE")
        settings.update(changes)
        return SimpleNamespace(cycles=SimpleNamespace(**settings),
                               view_layers=[SimpleNamespace(use=True, samples=0)])

    def test_only_exact_sample_workloads_enter_per_sample_history(self):
        self.assertTrue(worker._whole_timing_is_exact(self.scene()))
        for changes in ({"use_adaptive_sampling": True}, {"time_limit": 1}, {"use_sample_subset": True}):
            with self.subTest(changes=changes):
                self.assertFalse(worker._whole_timing_is_exact(self.scene(**changes)))

    def test_effective_layer_overrides_are_excluded(self):
        scene = self.scene()
        scene.view_layers[0].samples = 64
        self.assertFalse(worker._whole_timing_is_exact(scene))
        scene.cycles.use_layer_samples = "IGNORE"
        self.assertTrue(worker._whole_timing_is_exact(scene))
        scene.cycles.use_layer_samples = "USE"
        scene.view_layers[0].use = False
        self.assertTrue(worker._whole_timing_is_exact(scene))


if __name__ == "__main__":
    unittest.main()
