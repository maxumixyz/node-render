"""Run the unit and job-compiler tests against code extracted from an install ZIP."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--addon-zip", required=True, type=Path)
    args = parser.parse_args()
    src = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="nr-package-") as workspace:
        root = Path(workspace).resolve()
        addon = root / "addon/node_render"
        with zipfile.ZipFile(args.addon_zip) as archive:
            for member in archive.namelist():
                if not (addon / member).resolve().is_relative_to(addon):
                    raise ValueError("Invalid path in extension package")
            archive.extractall(addon)
        tests = root / "tests"
        tests.mkdir()
        for file in (src / "tests").glob("test*.*"):
            shutil.copyfile(file, tests / file.name)
        (root / "scripts").mkdir()
        shutil.copyfile(src / "scripts/node_render.js", root / "scripts/node_render.js")
        subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(tests), "-v"], cwd=root, check=True)
        subprocess.run(["node", str(tests / "test_compiler.js")], cwd=root, check=True)


if __name__ == "__main__":
    main()
