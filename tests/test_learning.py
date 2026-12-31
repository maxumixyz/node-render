import concurrent.futures
import importlib.util
import itertools
import json
import math
import multiprocessing
from pathlib import Path
import random
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("node_render_learning", ROOT / "addon/node_render/core/learning.py")
learning = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(learning)
NOW = 1800000000.0


def observation(index=0, **changes):
    record = {
        "event_id": f"event-{index}", "job_id": f"job-{index}", "node_id": "node-a",
        "profile_key": "cpu-gpu-version-one", "scene_key": "project-scene-one",
        "settings_key": "4k-cycles-settings", "camera_key": "camera-one",
        "project_key": "project-one", "history_generation": 0,
        "frame": 10, "pixels": 3840 * 2160, "samples": 500,
        "render_seconds": 150.0, "timestamp": NOW - 100 + index,
        "timing_version": 2, "timing_source": "cycles-exr", "sampling_seconds": 150.0,
        "render_call_seconds": 150.0, "io_seconds": 0.0, "quantization_seconds": 0.01,
        "features": {"camera_position": [0, 0, 2], "camera_rotation": [1, 0, 0, 0],
                     "scene_scale": 10, "camera_fov": 0.9, "object_count": 100,
                     "light_count": 4, "geometry_key": "geometry-one", "material_key": "materials-one"},
    }
    if "render_seconds" in changes:
        record["sampling_seconds"] = changes["render_seconds"]
        record["render_call_seconds"] = changes["render_seconds"]
    record.update(changes)
    return record


def context(**changes):
    source = observation()
    result = {key: source[key] for key in learning._CONTEXT_KEYS + ("frame", "pixels", "features", "project_key", "history_generation")}
    result.update(changes)
    return result


def model(node, slope=None, overhead=0, confidence=0.9, relative_speed=1):
    return {"node_id": node, "seconds_per_sample": slope, "overhead_seconds": overhead,
            "confidence": confidence, "relative_speed": relative_speed}


def allocations(total, count, minimum=0):
    if count == 1:
        if total >= minimum:
            yield (total,)
        return
    for head in range(minimum, total - minimum * (count - 1) + 1):
        for tail in allocations(total - head, count - 1, minimum):
            yield (head,) + tail


class PersistenceTests(unittest.TestCase):
    def test_round_trip_and_idempotency(self):
        with tempfile.TemporaryDirectory() as directory:
            record = observation()
            self.assertTrue(learning.append_observation(directory, record, now=NOW))
            self.assertFalse(learning.append_observation(directory, record, now=NOW))
            saved = learning.load_observations(directory, now=NOW)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["samples"], 500)
            self.assertEqual(saved[0]["schema"], 2)
            self.assertNotIn("node-a", next(Path(directory).iterdir()).name)

    def test_concurrent_distinct_and_duplicate_events(self):
        with tempfile.TemporaryDirectory() as directory:
            records = [observation(i) for i in range(60)] + [observation(0)] * 12
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                results = list(pool.map(lambda record: learning.append_observation(directory, record, now=NOW), records))
            self.assertTrue(all(isinstance(result, bool) for result in results))
            self.assertEqual(len(learning.load_observations(directory, now=NOW)), 60)
            self.assertFalse(list(Path(directory).glob(".pending-*")))

    def test_partial_corrupt_and_unrelated_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            learning.append_observation(root, observation(), now=NOW)
            (root / ".pending-interrupted").write_text('{"event_id":', encoding="utf-8")
            (root / "personal-settings.json").write_text("keep me", encoding="utf-8")
            broken = learning._normalise(observation(1))
            (root / learning._filename(broken)).write_text("not json", encoding="utf-8")
            self.assertEqual(len(learning.load_observations(root, now=NOW)), 1)
            learning.prune_history(root, retain=1, now=NOW)
            self.assertEqual((root / "personal-settings.json").read_text(), "keep me")

    def test_conflicting_event_is_rejected_or_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            original = observation()
            learning.append_observation(directory, original, now=NOW)
            conflict = observation(render_seconds=300)
            with self.assertRaises(ValueError):
                learning.append_observation(directory, conflict, now=NOW)
            concurrent_conflict = learning._normalise(conflict)
            (Path(directory) / learning._filename(concurrent_conflict)).write_bytes(learning._canonical(concurrent_conflict))
            self.assertEqual(learning.load_observations(directory, now=NOW), [])

    def test_corrupt_same_payload_filename_can_be_repaired(self):
        with tempfile.TemporaryDirectory() as directory:
            record = learning._normalise(observation())
            path = Path(directory) / learning._filename(record)
            path.write_text("interrupted write")
            learning.append_observation(directory, record, now=NOW)
            self.assertEqual(len(learning.load_observations(directory, now=NOW)), 1)

    def test_retention_and_maximum_age(self):
        with tempfile.TemporaryDirectory() as directory:
            for i in range(20):
                learning.append_observation(directory, observation(i), retain=8, now=NOW)
            self.assertEqual(len(learning._record_files(directory)), 8)
            self.assertEqual(learning.load_observations(directory, max_records=3, now=NOW)[0]["event_id"], "event-19")
            self.assertEqual(learning.load_observations(directory, now=NOW + 91 * 86400), [])
            self.assertEqual(learning.prune_history(directory, now=NOW + 91 * 86400), 8)

    def test_invalid_timing_and_identity_do_not_enter_history(self):
        with tempfile.TemporaryDirectory() as directory:
            for updates in ({"render_seconds": float("nan")}, {"samples": 0}, {"samples": True},
                            {"overhead_seconds": 151}, {"node_id": ""}, {"schema": 99}):
                with self.subTest(updates=updates), self.assertRaises(ValueError):
                    learning.append_observation(directory, observation(**updates), now=NOW)
            self.assertEqual(learning.load_observations(directory, now=NOW), [])


class EstimationTests(unittest.TestCase):
    def test_timing_regimes_are_distinct_and_can_be_switched_idempotently(self):
        original = context()
        cooperative = learning.with_regime(original, "cooperative")
        whole = learning.with_regime(original, "whole-frame")
        self.assertNotEqual(cooperative["settings_key"], whole["settings_key"])
        self.assertEqual(learning.with_regime(cooperative, "cooperative"), cooperative)
        self.assertEqual(learning.with_regime(cooperative, "whole-frame"), whole)
        self.assertEqual(original["settings_key"], "4k-cycles-settings")

    def test_one_substantial_run_can_remove_next_probe(self):
        estimate = learning.estimate_node([observation()], context(frame=11), now=NOW)
        self.assertAlmostEqual(estimate["seconds_per_sample"], 0.3)
        self.assertGreaterEqual(estimate["confidence"], 0.55)
        self.assertFalse(learning.needs_calibration([estimate, dict(estimate, node_id="node-b")], 1000))
        self.assertAlmostEqual(learning.predict_seconds(estimate, 500), 150)

    def test_hardware_settings_scene_camera_and_resolution_are_strict(self):
        for change in ({"profile_key": "new-gpu"}, {"settings_key": "new-settings"},
                       {"scene_key": "another-project"}, {"camera_key": "new-camera"}, {"pixels": 1280 * 720},
                       {"shot_key": "new-shot"}, {"frame": 40}, {"changed": True}):
            with self.subTest(change=change):
                estimate = learning.estimate_node([observation()], context(**change), now=NOW)
                self.assertIsNone(estimate["seconds_per_sample"])
                self.assertEqual(estimate["confidence"], 0)

    def test_small_motion_reuses_history_and_large_changes_do_not(self):
        features = dict(context()["features"], camera_position=[0.5, 0, 2])
        estimate = learning.estimate_node([observation()], context(frame=11, features=features), now=NOW)
        self.assertIsNotNone(estimate["seconds_per_sample"])
        for updates in ({"camera_position": [5, 0, 2]}, {"camera_rotation": [0, 0, 1, 0]},
                        {"camera_fov": 0.2}, {"object_count": 300}, {"light_count": 20},
                        {"geometry_key": "different"}, {"material_key": "different"}):
            features = dict(context()["features"], **updates)
            with self.subTest(updates=updates):
                estimate = learning.estimate_node([observation()], context(features=features), now=NOW)
                self.assertIsNone(estimate["seconds_per_sample"])
                self.assertEqual(estimate["reason_code"], "scene_features_changed")

    def test_quaternion_sign_does_not_fake_a_cut(self):
        left = {"camera_rotation": [1, 0, 0, 0]}
        right = {"camera_rotation": [-1, 0, 0, 0]}
        self.assertFalse(learning.feature_change(left, right)["changed"])

    def test_measured_phase_and_fixed_cost_are_separate(self):
        records = [observation(i, samples=samples, sampling_seconds=0.2 * samples, render_call_seconds=3 + 0.2 * samples)
                   for i, samples in enumerate((64, 128, 256, 512, 1024))]
        estimate = learning.estimate_node(records, context(), now=NOW)
        self.assertAlmostEqual(estimate["seconds_per_sample"], 0.2)
        self.assertAlmostEqual(estimate["overhead_seconds"], 3)
        self.assertEqual(estimate["model"], "cycles-render-phase-v2")
        self.assertAlmostEqual(learning.predict_seconds(estimate, 100), 23)

    def test_a_single_outlier_does_not_rebalance_the_pool(self):
        records = [observation(i) for i in range(5)] + [observation(6, render_seconds=900)]
        estimate = learning.estimate_node(records, context(), now=NOW)
        self.assertAlmostEqual(estimate["seconds_per_sample"], 0.3)
        self.assertEqual(estimate["observations"], 5)

    def test_consistent_recent_slowdown_replaces_old_speed(self):
        records = [observation(i) for i in range(13)]
        records += [observation(i, render_seconds=300) for i in range(13, 16)]
        estimate = learning.estimate_node(records, context(), now=NOW)
        self.assertAlmostEqual(estimate["seconds_per_sample"], 0.6)
        self.assertEqual(estimate["observations"], 3)

    def test_short_cold_render_does_not_claim_a_warm_rate(self):
        estimate = learning.estimate_node([observation(samples=8, render_seconds=40, timing_source="render-call-proxy")], context(), now=NOW)
        self.assertLessEqual(estimate["confidence"], 0.5)
        self.assertFalse(estimate["cache_hit"])
        self.assertEqual(estimate["reason_code"], "timing_proxy")

    def test_warm_pilot_has_lower_confidence_and_production_supersedes_it(self):
        pilot = observation(samples=8, render_seconds=2, overhead_seconds=0, phase="pilot")
        estimate = learning.estimate_node([pilot], context(), now=NOW)
        self.assertEqual(estimate["source"], "pilot")
        self.assertAlmostEqual(estimate["seconds_per_sample"], 0.25)
        self.assertLessEqual(estimate["confidence"], 0.5)
        production = observation(1, render_seconds=150)
        estimate = learning.estimate_node([pilot, production], context(), now=NOW)
        self.assertEqual(estimate["source"], "history")
        self.assertAlmostEqual(estimate["seconds_per_sample"], 0.3)

    def test_old_and_future_records_are_not_trusted(self):
        for stamp in (NOW - 91 * 86400, NOW + 301):
            estimate = learning.estimate_node([observation(timestamp=stamp)], context(), now=NOW)
            self.assertIsNone(estimate["seconds_per_sample"])

    def test_calibration_budget_avoids_tiny_jobs(self):
        unknown = [model("a"), model("b")]
        self.assertTrue(learning.needs_calibration(unknown, 1000))
        self.assertFalse(learning.needs_calibration(unknown, 32, force=True))
        self.assertFalse(learning.needs_calibration(unknown[:1], 1000, force=True))

    def test_relative_prior_never_becomes_a_false_absolute_prediction(self):
        records = []
        for job in range(3):
            records.append(observation(job * 2, job_id=f"same-job-{job}", node_id="a", render_seconds=100))
            records.append(observation(job * 2 + 1, job_id=f"same-job-{job}", node_id="b", render_seconds=200))
        contexts = [context(node_id=node, scene_key="new-scene") for node in ("a", "b")]
        estimates = learning.estimate_nodes(records, contexts, now=NOW)
        self.assertTrue(all(m["source"] == "cross_scene_prior" for m in estimates))
        self.assertTrue(all(m["seconds_per_sample"] is None for m in estimates))
        plan = learning.build_plan(300, estimates)
        self.assertLessEqual(abs(plan[0]["length"] - 200), 1)
        self.assertTrue(all(item["predicted_seconds"] is None for item in plan))
        self.assertTrue(learning.needs_calibration(estimates, 300))

    def test_legacy_records_remain_readable_but_do_not_become_cache_hits(self):
        legacy = observation()
        for key in ("timing_version", "timing_source", "sampling_seconds", "render_call_seconds", "io_seconds", "quantization_seconds"):
            legacy.pop(key)
        with tempfile.TemporaryDirectory() as directory:
            learning.append_observation(directory, legacy, now=NOW)
            records = learning.load_observations(directory, now=NOW)
            self.assertEqual(records[0]["schema"], 1)
            estimate = learning.estimate_node(records, context(), now=NOW)
            self.assertFalse(estimate["cache_hit"])
            self.assertIsNone(estimate["seconds_per_sample"])
            self.assertEqual(estimate["reason_code"], "legacy_timing")

    def test_cold_setup_is_not_recharged_to_the_warm_remainder(self):
        record = observation(samples=100, sampling_seconds=10, render_call_seconds=11,
                             io_seconds=2, call_state="warm", cold_setup_seconds=20)
        cold = learning.model_from_observation(record, planning_state="cold", now=NOW)
        warm = learning.model_from_observation(record, planning_state="warm", now=NOW)
        self.assertAlmostEqual(cold["seconds_per_sample"], 0.1)
        self.assertEqual(cold["overhead_seconds"], 22)
        self.assertEqual(warm["overhead_seconds"], 3)
        self.assertEqual(cold["warm_overhead_seconds"], 3)

    def test_cold_pilot_does_not_claim_its_setup_is_warm_overhead(self):
        record = observation(samples=50, sampling_seconds=5, render_call_seconds=25,
                             io_seconds=2, call_state="cold", phase="pilot")
        cold = learning.model_from_observation(record, planning_state="cold", now=NOW)
        warm = learning.model_from_observation(record, planning_state="warm", now=NOW)
        self.assertEqual(cold["overhead_seconds"], 22)
        self.assertEqual(warm["overhead_seconds"], 2)
        self.assertEqual(warm["warm_overhead_source"], "io_only_unmeasured_sync")

    def test_alternating_speed_is_not_misreported_as_stable_history(self):
        records = [observation(index, render_seconds=150 if index % 2 else 300) for index in range(16)]
        estimate = learning.estimate_node(records, context(), now=NOW)
        self.assertFalse(estimate["cache_hit"])
        self.assertEqual(estimate["reason_code"], "unstable_history")

    def test_quantized_tiny_timings_are_explicitly_provisional(self):
        record = observation(samples=100, sampling_seconds=0.01, render_call_seconds=2)
        estimate = learning.estimate_node([record], context(), now=NOW)
        self.assertFalse(estimate["cache_hit"])
        self.assertEqual(estimate["reason_code"], "timing_too_short")

    def test_numeric_scene_changes_are_thresholded(self):
        original = dict(context()["features"], material_parameters={"roughness": 0.3},
                        light_parameters={"key": {"energy": 100}}, camera_dof={"enabled": True, "fstop": 4})
        small = dict(original, material_parameters={"roughness": 0.31}, light_parameters={"key": {"energy": 103}})
        self.assertFalse(learning.feature_change(original, small)["changed"])
        for changed in (dict(original, material_parameters={"roughness": 0.8}),
                        dict(original, light_parameters={"key": {"energy": 1000}}),
                        dict(original, camera_dof={"enabled": False, "fstop": 4})):
            self.assertTrue(learning.feature_change(original, changed)["changed"])


def reset_in_process(directory, repetitions):
    for _ in range(repetitions):
        learning.reset_performance(directory, "project-one", ["node-a"])


class GenerationTests(unittest.TestCase):
    def test_reset_scope_preserves_results_and_other_projects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = [observation(), observation(1, node_id="node-b"), observation(2, project_key="another-project")]
            for record in records:
                learning.append_observation(root, record, now=NOW)
            result = root / "render.png"
            result.write_bytes(b"published result")
            self.assertEqual(learning.reset_performance(root, "project-one", ["node-a"]), {"node-a": 1})
            active = learning.load_observations(root, now=NOW)
            self.assertEqual({r["event_id"] for r in active}, {"event-1", "event-2"})
            self.assertEqual(len(learning.load_observations(root, now=NOW, include_stale=True)), 3)
            self.assertEqual(len(learning._record_files(root)), 3)
            self.assertEqual(result.read_bytes(), b"published result")
            self.assertEqual(learning.read_generations(root, "project-one", ["node-a", "node-b"]), {"node-a": 1, "node-b": 0})
            self.assertEqual(learning.read_generations(root, "another-project", ["node-a"]), {"node-a": 0})

    def test_late_observation_cannot_resurrect_reset_history(self):
        with tempfile.TemporaryDirectory() as directory:
            captured = observation()
            learning.reset_performance(directory, "project-one", ["node-a"])
            with self.assertRaises(learning.StaleGenerationError):
                learning.append_observation(directory, captured, now=NOW)
            fresh = observation(1, history_generation=1)
            learning.append_observation(directory, fresh, now=NOW)
            self.assertTrue(learning.estimate_node(learning.load_observations(directory, now=NOW),
                                                 context(history_generation=1), now=NOW)["cache_hit"])

    def test_reset_racing_an_inflight_append_still_invalidates_it(self):
        with tempfile.TemporaryDirectory() as directory:
            entered, proceed = threading.Event(), threading.Event()
            original = learning._atomic_bytes

            def delayed(path, data):
                if learning._NAME.fullmatch(path.name):
                    entered.set()
                    self.assertTrue(proceed.wait(5))
                return original(path, data)

            with patch.object(learning, "_atomic_bytes", side_effect=delayed), concurrent.futures.ThreadPoolExecutor(2) as pool:
                appending = pool.submit(learning.append_observation, directory, observation(), now=NOW)
                self.assertTrue(entered.wait(5))
                resetting = pool.submit(learning.reset_performance, directory, "project-one", ["node-a"])
                proceed.set()
                self.assertTrue(appending.result(timeout=5))
                self.assertEqual(resetting.result(timeout=5), {"node-a": 1})
            self.assertEqual(learning.load_observations(directory, now=NOW), [])

    def test_reset_is_atomic_across_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            context = multiprocessing.get_context("spawn")
            processes = [context.Process(target=reset_in_process, args=(directory, 4)) for _ in range(4)]
            for process in processes:
                process.start()
            for process in processes:
                process.join(10)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(learning.read_generations(directory, "project-one", ["node-a"]), {"node-a": 16})

    def test_corrupt_reset_metadata_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            learning.reset_performance(directory, "project-one", ["node-a"])
            (Path(directory) / ".history-generations.json").write_text("broken")
            with self.assertRaises(ValueError):
                learning.append_observation(directory, observation(), now=NOW)
            with self.assertRaises(ValueError):
                learning.load_observations(directory, now=NOW)


class SharedDecisionTests(unittest.TestCase):
    def registrations(self, verified, generation=0):
        result = []
        for node in ("node-a", "node-b"):
            result.append({"context": context(node_id=node, history_generation=generation), "verified": verified})
        return result

    def test_cached_ui_and_registered_runtime_use_identical_allocations(self):
        records = [observation(samples=141, sampling_seconds=122.53, render_call_seconds=127.53, io_seconds=2),
                   observation(1, node_id="node-b", samples=639, sampling_seconds=92.24, render_call_seconds=94.24, io_seconds=2)]
        interface = learning.decide_plan(records, self.registrations(False), 800, now=NOW)
        runtime = learning.decide_plan(records, self.registrations(True), 800, now=NOW)
        self.assertEqual(interface["source"], "history")
        self.assertEqual(interface["allocation"], runtime["allocation"])
        self.assertIsNone(runtime["calibration"])
        self.assertTrue(interface["provisional"])
        self.assertFalse(runtime["provisional"])
        self.assertLess(runtime["allocation"][0]["length"], 130)
        self.assertEqual(sum(item["length"] for item in runtime["allocation"]), 800)

    def test_fresh_learning_is_bounded_and_samples_are_reserved(self):
        decision = learning.decide_plan([], self.registrations(True), 800, now=NOW)
        self.assertEqual(decision["source"], "calibration")
        self.assertIsNone(decision["allocation"])
        self.assertEqual(decision["calibration"]["samples_per_node"], 50)
        self.assertEqual(decision["calibration"]["reserved"], 100)
        self.assertTrue(decision["calibration"]["reused_samples"])
        small = learning.decide_plan([], self.registrations(True), 64, now=NOW)
        self.assertEqual(small["source"], "balanced")
        self.assertEqual([part["length"] for part in small["allocation"]], [32, 32])

    def test_reset_and_new_hardware_have_explicit_miss_reasons(self):
        record = observation()
        reset = learning.estimate_node([record], context(history_generation=1), now=NOW)
        changed = learning.estimate_node([record], context(profile_key="different"), now=NOW)
        self.assertEqual(reset["reason_code"], "performance_reset")
        self.assertEqual(changed["reason_code"], "hardware_changed")

    def test_only_cache_missing_nodes_are_measured_again(self):
        records = [observation(), observation(1, node_id="node-b")]
        registrations = self.registrations(True)
        registrations[1]["context"]["profile_key"] = "changed-gpu"
        decision = learning.decide_plan(records, registrations, 800, now=NOW)
        self.assertEqual(decision["source"], "calibration")
        self.assertEqual(decision["calibration"]["node_ids"], ["node-b"])
        self.assertEqual(decision["calibration"]["reserved"], 50)
        self.assertTrue(decision["estimates"][0]["cache_hit"])
        forced = learning.decide_plan(records, registrations, 800, now=NOW, force_calibration=True)
        self.assertEqual(forced["calibration"]["node_ids"], ["node-a", "node-b"])
        self.assertEqual(forced["calibration"]["reserved"], 100)

    def test_same_helper_constructs_canonical_ui_and_runtime_contexts(self):
        base = {"scene_key": "s", "settings_key": "r", "camera_key": "c"}
        ui = learning.history_context(base, "p", "n", "gpu", 2)
        runtime = learning.history_context(learning.with_regime(base, "cooperative"), "p", "n", "gpu", 2, "cooperative")
        self.assertEqual(ui, runtime)


class AllocationTests(unittest.TestCase):
    def assert_intervals(self, plan, total):
        self.assertEqual(sum(item["length"] for item in plan), total)
        offset = 0
        for item in plan:
            self.assertEqual(item["offset"], offset)
            self.assertGreaterEqual(item["length"], 0)
            offset += item["length"]

    def test_integer_allocation_matches_brute_force_optimum(self):
        randomizer = random.Random(20261205)
        for mandatory in (False, True):
            for _ in range(100):
                count = randomizer.randint(2, 4)
                total = randomizer.randint(count, 12)
                models = [model(str(i), randomizer.randint(1, 5), randomizer.randint(0, 8),
                                0.3 if mandatory else 0.9) for i in range(count)]
                plan = learning.build_plan(total, models)
                predicted = max(item["predicted_seconds"] for item in plan)
                optimum = min(max((m["overhead_seconds"] + m["seconds_per_sample"] * n) if n else 0
                                  for m, n in zip(models, shares))
                              for shares in allocations(total, count, 1 if mandatory else 0))
                self.assertAlmostEqual(predicted, optimum)
                self.assert_intervals(plan, total)

    def test_known_startup_cost_can_make_a_node_unhelpful(self):
        plan = learning.build_plan(100, [model("fast", 1), model("late", 1, 1000)])
        self.assertEqual([item["length"] for item in plan], [100, 0])
        forced = learning.build_plan(100, [model("fast", 1), model("late", 1, 1000)], allow_skip=False)
        self.assertGreater(forced[1]["length"], 0)

    def test_unknown_nodes_are_not_starved_and_do_not_get_seconds(self):
        plan = learning.build_plan(100, [model("known", 0.1), model("unknown", None, confidence=0)])
        self.assertTrue(all(item["length"] > 0 for item in plan))
        self.assertTrue(all(item["predicted_seconds"] is None for item in plan))
        self.assert_intervals(plan, 100)

    def test_zero_budget_and_more_nodes_than_samples(self):
        models = [model(str(i)) for i in range(8)]
        for total in (0, 1, 3, 8):
            plan = learning.build_plan(total, models)
            self.assert_intervals(plan, total)

    def test_large_random_pools_conserve_ranges(self):
        randomizer = random.Random(47)
        for _ in range(500):
            count = randomizer.randint(1, 32)
            total = randomizer.randint(0, 200000)
            models = [model(str(i), 10 ** randomizer.uniform(-3, 2), randomizer.uniform(0, 20),
                            randomizer.random()) for i in range(count)]
            plan = learning.build_plan(total, models)
            self.assert_intervals(plan, total)
            if total >= count:
                self.assertTrue(all(item["length"] >= 1 for item in plan))

    def test_rejects_invalid_or_ambiguous_models(self):
        cases = [[], [model("a", 0)], [model("a", -1)], [model("a", math.inf)],
                 [model("a", 1), model("a", 2)], [model("a", 1, confidence=2)],
                 [model("a", None, relative_speed=0)]]
        for models in cases:
            with self.subTest(models=models), self.assertRaises(ValueError):
                learning.build_plan(100, models)


if __name__ == "__main__":
    unittest.main()
