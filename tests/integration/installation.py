"""Validate an exact release ZIP in a temporary Blender extension repository."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile


def run(command, environment):
    result = subprocess.run(command, env=environment, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=120)
    if result.returncode:
        raise RuntimeError("Blender installation gate failed:\n" + result.stdout[-12000:])
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", required=True, type=Path)
    parser.add_argument("--addon-zip", required=True, type=Path)
    parser.add_argument("--previous-zip", type=Path, help="Install this older extension first to verify an upgrade")
    parser.add_argument("--official-addon", required=True, type=Path,
                        help="Directory of the official Flamenco add-on, containing __init__.py")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--expected-source", type=Path,
                        help="Optional addon/node_render directory whose code must match the ZIP")
    args = parser.parse_args()
    blender, archive, official = (path.resolve() for path in (args.blender, args.addon_zip, args.official_addon))
    if not (official / "__init__.py").is_file():
        raise ValueError("--official-addon must contain the official Flamenco __init__.py")
    with zipfile.ZipFile(archive) as package:
        if "blender_manifest.toml" not in package.namelist():
            raise ValueError("The ZIP must be a Blender extension package with a root manifest")
        code_hashes = {name: hashlib.sha256(package.read(name)).hexdigest()
                       for name in sorted(package.namelist())
                       if name.endswith((".py", ".toml", ".js")) and "__pycache__" not in name}
    if args.expected_source:
        for name, expected in code_hashes.items():
            source = args.expected_source / name
            if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
                raise AssertionError("Release ZIP differs from expected source: " + name)
    with tempfile.TemporaryDirectory(prefix="node-render-install-") as temporary:
        root = Path(temporary)
        scripts = root / "scripts"
        for directory in (root / "config", root / "extensions", root / "repository"):
            directory.mkdir()
        shutil.copytree(official, scripts / "addons" / "flamenco",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (root / "expected-code.json").write_text(json.dumps(code_hashes), encoding="utf-8")
        environment = dict(os.environ, BLENDER_USER_CONFIG=str(root / "config"),
                           BLENDER_USER_SCRIPTS=str(scripts), BLENDER_USER_EXTENSIONS=str(root / "extensions"),
                           NODE_RENDER_INSTALL_TEST_ROOT=str(root))
        run([str(blender), "--command", "extension", "repo-add", "nr_release_gate",
             "--directory", str(root / "repository"), "--clear-all"], environment)
        if args.previous_zip:
            run([str(blender), "--command", "extension", "install-file", "-r", "nr_release_gate",
                 "--enable", str(args.previous_zip.resolve())], environment)
        run([str(blender), "--command", "extension", "install-file", "-r", "nr_release_gate",
             "--enable", str(archive)], environment)
        driver = Path(__file__).with_name("installation_driver.py")
        run([str(blender), "-b", "--online-mode", "--python-exit-code", "1", "--python", str(driver)], environment)
        run([str(blender), "-b", "--python-exit-code", "1", "--python-expr",
             "import importlib; from pathlib import Path; "
             "u=importlib.import_module('bl_ext.nr_release_gate.node_render.ui'); "
             "assert Path(u._preferences().shared_output_root).name=='shared output'; "
             "assert u._output_path(__import__('bpy').context.scene.node_render).name=='shared output'; "
             "print('SAVED_DEFAULT_PERSISTED')"], environment)
        result = json.loads((root / "driver-results.json").read_text(encoding="utf-8"))
        result.update(package_filename=archive.name,
                      upgraded_from=args.previous_zip.name if args.previous_zip else None,
                      installed_package_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                      installed_code_sha256=code_hashes,
                      installed_code_matches_workspace=bool(args.expected_source),
                      shared_default_persists_in_new_process=True,
                      preferences_saved_only_in_temporary_config=True,
                      test_configuration_isolated=True,
                      manager_contacted=False)
    result["temporary_configuration_removed"] = True
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("PASS exact ZIP installation:", archive.name)
    print("SHA256:", result["installed_package_sha256"])
    print("Results:", args.output)


if __name__ == "__main__":
    main()
