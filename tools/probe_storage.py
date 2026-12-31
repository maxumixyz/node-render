"""Round-trip generated small and large files through the production publisher."""
import argparse
import json
from pathlib import Path
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon/node_render/runtime"))
import storage
from state import digest_file


def run(destination, mib):
    destination = Path(destination)
    if not destination.is_absolute() or not destination.is_dir():
        raise ValueError("Choose an existing absolute directory")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="nr-io-") as local, tempfile.TemporaryDirectory(
            prefix="nr-io-", dir=destination) as shared:
        for size in (503, mib * 1024 * 1024 + 7):
            source = Path(local) / "本地 source.bin"
            with source.open("wb") as stream:
                remaining = size
                while remaining:
                    block = os.urandom(min(1024 * 1024, remaining))
                    stream.write(block)
                    remaining -= len(block)
            expected = digest_file(source)
            target = Path(shared) / f"传输 {size}.bin"
            result = storage.publish_file(source, target, expected)
            reused = storage.publish_file(source, target, expected)
            fetched = storage.fetch_file(target, Path(local) / f"readback-{size}.bin", expected)
            if not reused["reused"] or result["bytes"] != size or fetched["sha256"] != expected:
                raise RuntimeError("Round-trip or reuse verification failed")
            print(json.dumps({"bytes": size, "sha256": expected, "publish_seconds": result["seconds"],
                              "readback_seconds": fetched["seconds"], "reused": True}))
    print(json.dumps({"passed": True, "seconds": time.monotonic() - started,
                      "free_bytes": shutil.disk_usage(destination).free}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--mib", type=int, default=160)
    args = parser.parse_args()
    if not 1 <= args.mib <= 1024:
        parser.error("--mib must be between 1 and 1024")
    run(args.destination, args.mib)
