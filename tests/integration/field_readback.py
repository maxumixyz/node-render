"""Verify a finished cooperative frame and compare its displayed pixels with a native reference."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked(root, relative, expected):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or digest(path) != expected:
        raise ValueError(f"Missing or damaged job artifact: {relative}")
    return path


def measure(root, frame, reference=None):
    root = Path(root).resolve()
    report = json.loads((root / f"frame_{frame:06d}" / "performance.json").read_text(encoding="utf-8"))
    if report["status"] != "completed" or report["mode"] != "samples":
        raise ValueError("Choose a completed, sample-shared frame")
    final = checked(root, report["output"], report["sha256"])
    parts = sorted((part for node in report["nodes"] for part in node["parts"]), key=lambda p: p["offset"])
    offset = 0
    for part in parts:
        if part["offset"] != offset or part["length"] < 1:
            raise ValueError("Gap, duplicate or overlap in the sample contributions")
        checked(root, part["file"], part["sha256"])
        offset += part["length"]
    if offset != report["requested_samples"] or offset != report["contributed_samples"]:
        raise ValueError("Final contributions differ from the requested sample budget")
    result = {"version": report["version"], "intervals": [[p["offset"], p["length"]] for p in parts],
              "samples_verified": offset, "image_sha256": report["sha256"], "plan": report["plan"]["source"]}
    if reference is not None:
        with Image.open(reference) as left, Image.open(final) as right:
            if left.mode != right.mode or left.size != right.size:
                raise ValueError("Reference and output use different image modes or dimensions")
            a = np.asarray(left)
            b = np.asarray(right)
            if a.dtype != np.uint8 or b.dtype != np.uint8:
                raise ValueError("Displayed code comparisons currently use 8-bit PNG or JPEG")
            delta = np.abs(a.astype(np.int16) - b.astype(np.int16))
            result["display_codes"] = {"size": list(left.size), "mode": left.mode,
                                       "rms": float(np.sqrt(np.mean(np.square(delta, dtype=np.float64)))),
                                       "p99": float(np.percentile(delta, 99)), "max": int(delta.max()),
                                       "fraction_above_two": float((delta > 2).mean())}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_root", type=Path)
    parser.add_argument("--frame", type=int, default=1)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.job_root, args.frame, args.reference), indent=2))
