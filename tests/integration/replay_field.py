"""Replay retained sample EXRs into a new directory, then check their independent weighted Combined."""
import argparse
import json
from pathlib import Path
import subprocess
import sys


def replay(args):
    import bpy
    sys.path.insert(0, str(args.runtime.resolve()))
    import exr
    import image_io
    import postprocess
    import storage
    from state import digest_file

    root = args.job_root.resolve()
    state = json.loads((root / f"frame_{args.frame:06d}" / "state.json").read_text(encoding="utf-8"))
    scene = bpy.context.scene
    scene.frame_set(args.frame)
    total = scene.cycles.samples
    parts = sorted((p for t in state["tickets"].values() for p in t["receipt"]["parts"]),
                   key=lambda p: p["offset"])
    exr.validate_intervals(parts, total)
    copies = []
    for index, part in enumerate(parts):
        source = (root / part["file"]).resolve()
        if not source.is_relative_to(root):
            raise ValueError("Sample path is outside the job folder")
        local = args.output / f"input-{index}.exr"
        storage.fetch_file(source, local, part["sha256"])
        exr.inspect(local, part["length"])
        copies.append(local)
    denoise = postprocess.denoise_settings(scene)
    linear = args.output / "merged.exr"
    method = exr.merge_images(copies, linear, scene)
    metadata = exr.inspect(linear, total)
    if scene.use_nodes and scene.render.use_compositing:
        raise ValueError("This read-only replay requires a plain beauty output with the compositor inactive")
    final = postprocess.composite(scene, linear, args.output / "frame", denoise)
    report = {"blender": bpy.app.version_string, "samples": total, "size": metadata["dimensions"],
              "sha256": digest_file(final), "image": image_io.validate_image(final), "method": method,
              "intervals": [[p["offset"], p["length"]] for p in parts]}
    (args.output / "replay.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def independent_check(output):
    import numpy as np
    import OpenEXR
    report = json.loads((output / "replay.json").read_text(encoding="utf-8"))
    sums, faults = {}, {}
    for index, (_, count) in enumerate(report["intervals"]):
        with OpenEXR.File(str(output / f"input-{index}.exr"), separate_channels=True) as image:
            for channel, data in image.channels().items():
                pixels = data.pixels
                bad = int(np.count_nonzero(~np.isfinite(pixels)))
                if bad:
                    faults[f"{index}/{channel}"] = bad
                if channel.rsplit(".", 2)[-2:-1] == ["Combined"]:
                    weighted = pixels.astype(np.float64) * count
                    if channel in sums:
                        sums[channel] += weighted
                    else:
                        sums[channel] = weighted
    errors = []
    if not sums:
        raise ValueError("No named Combined channels")
    with OpenEXR.File(str(output / "merged.exr"), separate_channels=True) as image:
        for channel, value in sums.items():
            expected = value / report["samples"]
            actual = image.channels()[channel].pixels
            np.testing.assert_allclose(actual, expected, rtol=5e-6, atol=5e-6)
            errors.append(np.abs(actual - expected))
    report.update(nonfinite_by_input_channel=faults, weighted_max_abs=max(float(e.max()) for e in errors),
                  weighted_rms=float(np.sqrt(np.mean([np.mean(e * e) for e in errors]))))
    (output / "independent.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", type=Path)
    parser.add_argument("--blend", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--job-root", type=Path, required=True)
    parser.add_argument("--frame", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inside", action="store_true")
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    args = parser.parse_args(argv)
    args.output = args.output.resolve()
    if args.inside:
        replay(args)
    else:
        if not args.blender:
            parser.error("--blender is required")
        if args.output.is_relative_to(args.job_root.resolve()):
            parser.error("Use a new output directory outside the historical job")
        args.output.mkdir(parents=True, exist_ok=False)
        subprocess.run([str(args.blender), "-b", "--factory-startup", "--disable-autoexec", str(args.blend),
                        "--python-exit-code", "1", "--python", str(Path(__file__).resolve()),
                        "--", "--inside", *argv], check=True)
        independent_check(args.output)
