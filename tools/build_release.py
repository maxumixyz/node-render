"""Build and validate the Blender extension and its source release bundle."""

from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {"__pycache__", ".git", ".venv", "dist", "build", "test-output", ".node-render"}


def files_under(directory):
    return sorted(path for path in directory.rglob("*")
                  if path.is_file() and not path.is_symlink()
                  and not any(part in EXCLUDED for part in path.relative_to(directory).parts)
                  and path.suffix not in {".pyc", ".pyo", ".blend1", ".blend2"})


def copy_tree(source, destination):
    for file in files_under(source):
        target = destination / file.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)


def synchronize():
    addon = ROOT / "addon/node_render"
    (addon / "resources").mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "scripts/node_render.js", addon / "resources/node_render.js")
    shutil.copyfile(addon / "compat.py", addon / "runtime/compat.py")
    copy_tree(addon / "core", addon / "runtime/core")


def sha256(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def archive(directory, destination):
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for file in files_under(directory):
            entry = zipfile.ZipInfo(file.relative_to(directory).as_posix(), date_time=(2026, 12, 4, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            output.writestr(entry, file.read_bytes())


def build(blender, destination):
    synchronize()
    addon = ROOT / "addon/node_render"
    manifest = tomllib.loads((addon / "blender_manifest.toml").read_text(encoding="utf-8"))
    version = manifest["version"]
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    extension = destination / f"node_render-{version}.zip"
    bundle = destination / f"Node_Render_{version}_Release.zip"
    with tempfile.TemporaryDirectory(prefix="node-render-build-") as temporary:
        staging = Path(temporary)
        environment = dict(os.environ)
        for name, folder in (("BLENDER_USER_CONFIG", "config"),
                             ("BLENDER_USER_SCRIPTS", "scripts"),
                             ("BLENDER_USER_EXTENSIONS", "extensions")):
            location = staging / "blender-user" / folder
            location.mkdir(parents=True)
            environment[name] = str(location)
        package = staging / "extension"
        copy_tree(addon, package)
        shutil.copyfile(ROOT / "LICENSE", package / "LICENSE")
        shutil.copyfile(ROOT / "NOTICE.md", package / "NOTICE.md")
        (package / "docs").mkdir(exist_ok=True)
        for name in ("INSTALLATION.md", "COMPATIBILITY.md", "UPGRADE_0.4.4.zh-CN.md"):
            shutil.copyfile(ROOT / "docs" / name, package / "docs" / name)
        for file in files_under(package):
            os.utime(file, (1796342400, 1796342400))
        subprocess.run([str(blender), "--command", "extension", "validate", str(package)],
                       env=environment, check=True)
        subprocess.run([str(blender), "--command", "extension", "build", "--source-dir", str(package),
                        "--output-filepath", str(extension)], env=environment, check=True)
        subprocess.run([str(blender), "--command", "extension", "validate", str(extension)],
                       env=environment, check=True)
        release = staging / "release"
        copy_tree(ROOT, release / "source")
        (release / "install").mkdir(parents=True)
        shutil.copyfile(extension, release / "install" / extension.name)
        copy_tree(ROOT / "docs", release / "docs")
        for document in (release / "docs").rglob("*.md"):
            content = document.read_text(encoding="utf-8")
            document.write_text(content.replace("](../tests/", "](../source/tests/"), encoding="utf-8")
        copy_tree(ROOT / "publish", release / "publish")
        shutil.copyfile(ROOT / "START_HERE.zh-CN.md", release / "START_HERE.zh-CN.md")
        shutil.copyfile(ROOT / "LICENSE", release / "LICENSE")
        sums = "\n".join(sha256(file) + "  " + file.relative_to(release).as_posix()
                         for file in files_under(release)) + "\n"
        (release / "SHA256SUMS.txt").write_text(sums, encoding="utf-8")
        archive(release, bundle)
    checksums = destination / "SHA256SUMS.txt"
    checksums.write_text(sha256(extension) + "  " + extension.name + "\n" +
                         sha256(bundle) + "  " + bundle.name + "\n", encoding="utf-8")
    receipt = [{"file": file.name, "bytes": file.stat().st_size, "sha256": sha256(file)}
               for file in (extension, bundle)]
    (destination / "build_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--blender", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    arguments = parser.parse_args()
    build(arguments.blender.resolve(), arguments.output)
