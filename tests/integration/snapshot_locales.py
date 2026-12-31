"""Compare scene keys after an old .blend is opened in different Blender UI languages.

Run with the original and the job snapshot. This tool opens both read-only.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def inside(blend, locale, runtime, output):
    import bpy
    sys.path.insert(0, runtime)
    import worker
    preferences = bpy.context.preferences.view
    preferences.language = locale
    preferences.use_translate_new_dataname = True
    bpy.ops.wm.open_mainfile(filepath=blend, load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    scene.frame_set(scene.frame_current)
    context = worker.scene_context(scene, "legacy-scene-test")
    data = {
        "locale": bpy.app.translations.locale,
        "material_key": context["features"]["material_key"],
        "render_key": worker._render_key(scene, context),
        "blender_build": bpy.app.build_hash.decode(),
    }
    Path(output).write_text(json.dumps(data), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("blender", "runtime", "original", "snapshot", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    receipt = {}
    with tempfile.TemporaryDirectory(prefix="node-render-locale-") as folder:
        temp = Path(folder)
        env = dict(os.environ)
        for name in ("CONFIG", "SCRIPTS", "EXTENSIONS"):
            target = temp / name
            target.mkdir()
            env["BLENDER_USER_" + name] = str(target)
        for kind in ("original", "snapshot"):
            values = []
            for locale in ("zh_HANS", "en_US"):
                result = temp / "measurement.json"
                subprocess.run([str(args.blender.resolve()), "-b", "--factory-startup",
                                "--python-exit-code", "1", "--python", str(Path(__file__).resolve()),
                                "--", str(getattr(args, kind).resolve()), locale,
                                str(args.runtime.resolve()), str(result)], env=env, check=True, timeout=120)
                values.append(json.loads(result.read_text(encoding="utf-8")))
            receipt[kind] = {"measurements": values, "same_render_key": values[0]["render_key"] == values[1]["render_key"]}
    args.output.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    if not receipt["snapshot"]["same_render_key"]:
        raise ValueError("Workers using the same snapshot disagree on its scene key")


if __name__ == "__main__":
    if "--" in sys.argv:
        inside(*sys.argv[sys.argv.index("--") + 1:])
    else:
        main()
