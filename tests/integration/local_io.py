"""Exercise local saving, shared publication and retry reuse with real Cycles renders."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import traceback
import uuid


HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[1] / "addon/node_render/runtime"


def blender_main(output, runtime, selected=None):
    import bpy
    from unittest.mock import patch

    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(runtime))
    from fixtures import make_scene
    import worker
    import image_io
    import exr
    import storage

    report = {"runtime_version": worker.VERSION, "blender_version": bpy.app.version_string,
              "blender_build_hash": bpy.app.build_hash.decode(), "device": "CPU",
              "platform": sys.platform, "cases": [],
              "scope": "Real Blender rendering with deterministic filesystem fault injection; local filesystem; physical SMB is tested separately"}
    original_local = storage.local_directory
    cache = output / "local-cache"

    @contextmanager
    def counted_renders():
        counter = {"renders": 0}

        @bpy.app.handlers.persistent
        def completed(*args):
            counter["renders"] += 1

        bpy.app.handlers.render_post.append(completed)
        try:
            yield counter
        finally:
            if completed in bpy.app.handlers.render_post:
                bpy.app.handlers.render_post.remove(completed)

    def setup(name):
        scene = make_scene("diffuse")
        scene.cycles.samples = 8
        scene.cycles.use_denoising = False
        scene.use_nodes = False
        scene.render.use_compositing = False
        bpy.context.view_layer.update()
        root = output / name / uuid.uuid4().hex
        root.mkdir(parents=True)
        fixture = root / "fixture.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(fixture))
        identity = {"id": "fixture-worker", "name": "Local I/O fixture worker"}
        cfg = {"version": worker.VERSION, "job_id": root.name, "frame": 1, "samples": 8,
               "project_key": "local-io-fixture", "scene": scene.name, "nodes": [identity],
               "mode": "STILL", "learning_mode": "AUTO", "frame_count": 1}
        context, profile = worker._context(scene, cfg, identity)
        render_key = worker._render_key(scene, context)
        directory = root / "frame_000001"
        initial = {"schema": 2, "job_id": cfg["job_id"], "frame": 1,
                   "config_hash": worker.digest_json(cfg), "slot_count": 1, "render_key": render_key,
                   "plan": {"mode": "samples", "source": "fixture", "calibration": None,
                            "active_slots": [0], "allocation": [{"offset": 0, "length": 8, "slot": 0,
                                                                  "node_id": identity["id"]}]}}
        denoise = worker.denoise_settings(scene)
        requirements = exr.output_requirements(scene, denoise)
        worker._prepare_samples(scene, 8, denoise)
        return {"scene": scene, "root": root, "directory": directory, "fixture": fixture,
                "identity": identity, "cfg": cfg, "context": context, "profile": profile,
                "initial": initial, "denoise": denoise, "requirements": requirements}

    def claim(job):
        ticket, finished = worker.claim_slot(job["directory"], "sample-task", job["identity"]["id"],
                                            [job["identity"]["id"]], job["initial"])
        assert not finished
        attempt = job["directory"] / "attempts" / ticket["token"]
        attempt.mkdir(parents=True)
        return ticket, attempt

    def part(job, ticket, attempt):
        return worker._part(job["scene"], job["cfg"], job["root"], job["directory"], attempt,
                            ticket.get("checkpoints", {}), "sample-task", ticket["token"], "production",
                            0, 8, [80, 64], job["context"], job["identity"], "cold",
                            profile=job["profile"], requirements=job["requirements"])

    def ticket_record(job):
        return worker.read_json(job["directory"] / "state.json")["tickets"]["sample-task"]

    def local_scope(job):
        scope = worker._cache_scope(job["cfg"], job["identity"], "sample-task", job["context"],
                                    job["initial"]["render_key"], "samples")
        scope.update(name="production", offset=0, length=8, total=8, dimensions=[80, 64],
                     requirements=job["requirements"])
        return scope

    def validate_part(job, result):
        published = job["root"] / result["file"]
        assert result["sha256"] == worker.digest_file(published)
        exr.inspect(published, 8, dimensions=[80, 64])
        exr.validate_output_pixels(published, job["requirements"])
        assert ticket_record(job)["checkpoints"]["production"] == result
        return {"sha256": result["sha256"], "checkpoint_valid": True,
                "save_attempts": result["save_attempts"], "transfer_attempts": result["transfer_attempts"],
                "reused_local_result": result["reused_local_result"]}

    def record(name, operation):
        if selected and name not in selected:
            return
        try:
            details = operation()
            report["cases"].append({"name": name, "status": "passed", **details})
            print("LOCAL_IO_CASE_PASSED", name, flush=True)
        except Exception as error:
            report["cases"].append({"name": name, "status": "failed", "error": str(error),
                                    "traceback": traceback.format_exc()})
            print("LOCAL_IO_CASE_FAILED", name, repr(error), flush=True)
        (output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def silent_save(permanent):
        job = setup("permanent-save" if permanent else "transient-save")
        first, attempt = claim(job)
        original = image_io.save_result
        validations = []

        def save(scene, destination, validator=image_io.validate_image, attempts=2):
            def corrupt_then_validate(path):
                validations.append(str(path))
                if permanent or len(validations) == 1:
                    path = Path(path)
                    with path.open("r+b") as stream:
                        stream.truncate(80)
                return validator(path)

            return original(scene, destination, corrupt_then_validate, attempts)

        caught = None
        with counted_renders() as counter, patch.object(image_io, "save_result", side_effect=save):
            try:
                result = part(job, first, attempt)
            except image_io.RenderSaveError as error:
                caught = error
        assert counter["renders"] == 1, counter
        assert len(validations) == 2, validations
        if permanent:
            assert caught is not None
            assert not ticket_record(job).get("checkpoints")
            assert not ticket_record(job).get("complete")
            assert not (storage.local_directory(local_scope(job)) / "result.json").exists()
            assert not list(attempt.glob("*.exr"))
            return {"renders": 1, "save_attempts": 2, "checkpoint_written": False,
                    "invalid_result_published": False, "rejected_with": str(caught)}
        assert caught is None
        assert result["save_attempts"] == 2
        return {"renders": 1, **validate_part(job, result)}

    def partial_transfer():
        job = setup("transient-copy")
        first, attempt = claim(job)
        original = storage._copy_verified
        calls = []

        def copy(source, temporary, expected, size):
            calls.append(str(temporary))
            if len(calls) == 1:
                Path(temporary).write_bytes(Path(source).read_bytes()[:100])
                assert not (attempt / "production.exr").exists()
                raise OSError("Injected transfer interruption after 100 bytes")
            return original(source, temporary, expected, size)

        with counted_renders() as counter, patch.object(storage, "_copy_verified", side_effect=copy):
            result = part(job, first, attempt)
        assert counter["renders"] == 1 and len(calls) == 2, (counter, calls)
        assert not list(attempt.glob(".node-render-transfer-*.tmp"))
        return {"renders": 1, **validate_part(job, result)}

    def exhausted_transfer():
        job = setup("exhausted-copy")
        first, attempt = claim(job)
        with counted_renders() as counter:
            with patch.object(storage, "_copy_verified", side_effect=OSError("Injected shared disk unavailable")):
                try:
                    part(job, first, attempt)
                except storage.TransferError:
                    pass
                else:
                    raise AssertionError("Transfer exhaustion was accepted")
            assert counter["renders"] == 1
            assert not ticket_record(job).get("checkpoints")
            local = storage.local_directory(local_scope(job))
            retained = worker.read_json(local / "result.json")
            assert worker.digest_file(local / "samples.exr") == retained["part"]["sha256"]
            retry, retry_attempt = claim(job)
            result = part(job, retry, retry_attempt)
            assert counter["renders"] == 1, "Retry rendered already validated samples again"
        assert result["reused_local_result"]
        assert result["seconds"] == retained["part"]["seconds"]
        assert result["save_seconds"] == retained["part"]["save_seconds"]
        assert not (local / "result.json").exists(), "Committed payload was not cleaned up"
        return {"renders_across_two_attempts": 1, "retained_sha256": retained["part"]["sha256"],
                **validate_part(job, result)}

    def scope_isolation():
        job = setup("scope-isolation")
        scope = local_scope(job)
        variations = [scope, dict(scope, node_id="different-worker"),
                      dict(scope, profile_key="different-device-profile"), dict(scope, config_hash="different-config")]
        results = []
        with counted_renders() as counter:
            for index, variant in enumerate(variations):
                attempt = job["root"] / ("attempt-" + str(index))
                attempt.mkdir()
                result = worker._subset(job["scene"], job["root"], attempt, "production", 0, 8, 8, [80, 64],
                                        job["requirements"], cache_scope=variant)
                assert not result["reused_local_result"]
                results.append(result)
            assert counter["renders"] == 4
            retry = job["root"] / "retry-original-scope"
            retry.mkdir()
            result = worker._subset(job["scene"], job["root"], retry, "production", 0, 8, 8, [80, 64],
                                    job["requirements"], cache_scope=scope)
            assert result["reused_local_result"]
            assert counter["renders"] == 4
        return {"distinct_scopes": 4, "renders": 4, "same_scope_retry_rendered": False,
                "sha256": result["sha256"]}

    def native_transfer_reuse():
        job = setup("native-transfer")
        bpy.ops.wm.open_mainfile(filepath=str(job["fixture"]))
        current = bpy.context.scene
        scope = worker._cache_scope(job["cfg"], job["identity"], "native-task", job["context"],
                                    job["initial"]["render_key"], "whole")
        attempt = job["root"] / "native-attempt"
        attempt.mkdir()
        with counted_renders() as counter:
            with patch.object(storage, "_copy_verified", side_effect=OSError("Injected native-image share interruption")):
                try:
                    worker._whole_frame(current, job["root"], attempt, cache_scope=scope)
                except storage.TransferError:
                    pass
                else:
                    raise AssertionError("Native transfer exhaustion was accepted")
            assert counter["renders"] == 1
            retry = job["root"] / "native-retry"
            retry.mkdir()
            result = worker._whole_frame(current, job["root"], retry, cache_scope=scope)
            assert counter["renders"] == 1, "Native retry rendered again"
        assert result["reused_local_result"]
        for item in result["files"]:
            path = job["root"] / item["file"]
            assert worker.digest_file(path) == item["sha256"]
            image_io.validate_image(path)
        return {"renders_across_two_attempts": 1, "files": len(result["files"]),
                "reused_local_result": True, "sha256": result["sha256"]}

    def merge_publication_reuse():
        job = setup("merge-publication")
        ticket, attempt = claim(job)
        result = part(job, ticket, attempt)
        receipt = {"slot": 0, "node_id": job["identity"]["id"], "node_name": job["identity"]["name"],
                   "profile": job["profile"], "profile_key": job["context"]["profile_key"],
                   "render_key": job["initial"]["render_key"], "attempts": 1, "parts": [result],
                   "mode": "samples", "denoise": job["denoise"], "output_requirements": job["requirements"]}
        worker.commit_ticket(job["directory"], "sample-task", ticket["token"], receipt)
        bpy.ops.wm.open_mainfile(filepath=str(job["fixture"]))
        current = bpy.context.scene
        original_copy = storage._copy_verified

        def failed_final(source, temporary, expected, size):
            if Path(temporary).parent == job["root"] / "frames":
                Path(temporary).write_bytes(b"partial-final")
                raise OSError("Injected final-publication interruption")
            return original_copy(source, temporary, expected, size)

        original_merge, original_composite = exr.merge_images, worker.composite
        with counted_renders() as counter, patch.object(exr, "merge_images", wraps=original_merge) as merger, \
                patch.object(worker, "composite", wraps=original_composite) as composite:
            with patch.object(storage, "_copy_verified", side_effect=failed_final):
                try:
                    worker.merge_frame(current, job["cfg"], job["root"], job["identity"], "merge-task")
                except storage.TransferError:
                    pass
                else:
                    raise AssertionError("Interrupted merge publication was accepted")
            assert not (job["directory"] / "complete.json").exists()
            assert not (job["root"] / "frames" / "frame_000001.png").exists()
            first_composites, first_renders = composite.call_count, counter["renders"]
            assert merger.call_count == 1 and first_composites == 1
            bpy.ops.wm.open_mainfile(filepath=str(job["fixture"]))
            worker.merge_frame(bpy.context.scene, job["cfg"], job["root"], job["identity"], "merge-task")
            assert merger.call_count == 1, "Retry merged valid sample files again"
            assert composite.call_count == first_composites, "Retry composited a validated final image again"
            assert counter["renders"] == first_renders, "Publication retry rendered again"
        completion = worker.read_json(job["directory"] / "complete.json")
        assert worker._published_valid(job["root"], completion)
        final = job["root"] / completion["output"]
        image_io.validate_image(final)
        return {"merges_across_two_attempts": 1, "composites_across_two_attempts": 1,
                "published_sha256": completion["sha256"], "completion_written_after_publication": True}

    with patch.object(storage, "local_directory", side_effect=lambda scope: original_local(scope, cache)), \
            patch.object(storage.time, "sleep"):
        record("silent_truncated_save_retries_without_rerender", lambda: silent_save(False))
        record("permanent_invalid_save_never_checkpoints", lambda: silent_save(True))
        record("partial_shared_copy_retries_without_rerender", partial_transfer)
        record("exhausted_transfer_reuses_validated_local_result", exhausted_transfer)
        record("worker_profile_configuration_cache_isolation", scope_isolation)
        record("native_frame_transfer_retry_avoids_rerender", native_transfer_reuse)
        record("merge_publication_retry_reuses_final_image", merge_publication_reuse)
    failures = [case for case in report["cases"] if case["status"] != "passed"]
    if failures:
        raise AssertionError(str(len(failures)) + " local I/O cases failed; see results.json")
    print("LOCAL_IO_PASSED", len(report["cases"]), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blender", type=Path)
    parser.add_argument("--runtime", type=Path, default=RUNTIME)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inside-blender", action="store_true")
    parser.add_argument("--cases", nargs="*")
    arguments = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else None)
    output = arguments.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if arguments.inside_blender:
        blender_main(output, arguments.runtime.resolve(), set(arguments.cases or ()))
        return
    if arguments.blender is None:
        parser.error("--blender is required")
    command = [str(arguments.blender.resolve()), "-b", "-t", "4", "--factory-startup", "--disable-autoexec",
               "--python-exit-code", "1", "--python", str(Path(__file__).resolve()), "--", "--inside-blender",
               "--runtime", str(arguments.runtime.resolve()), "--output", str(output)]
    if arguments.cases:
        command.extend(["--cases", *arguments.cases])
    with (output / "blender.log").open("w", encoding="utf-8") as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=300)
    if (output / "results.json").exists():
        report = json.loads((output / "results.json").read_text(encoding="utf-8"))
        print(json.dumps({"blender_version": report["blender_version"], "build": report["blender_build_hash"],
                          "runtime_version": report["runtime_version"], "cases": report["cases"]},
                         ensure_ascii=False, indent=2))
    if completed.returncode:
        raise SystemExit("Local I/O integration failed; see " + str(output / "blender.log"))


if __name__ == "__main__":
    main()
