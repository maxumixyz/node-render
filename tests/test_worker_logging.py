"""Exercise the Manager bootstrap and Worker logs on narrow Windows pipes."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addon/node_render"
sys.path.insert(0, str(ADDON / "runtime"))
from nr_log import log


class LoggingTests(unittest.TestCase):
    def test_bootstrap_preserves_unicode_runtime_argument(self):
        compiler = (ROOT / "scripts/node_render.js").read_text(encoding="utf-8")
        self.assertEqual(compiler, (ADDON / "resources/node_render.js").read_text(encoding="utf-8"))
        block = compiler.split("const RUNTIME_BOOTSTRAP = ", 1)[1].split(".join(", 1)[0]
        bootstrap = "\n".join(json.loads(block))
        with tempfile.TemporaryDirectory() as directory:
            worker = Path(directory).resolve() / "共享 folder" / "worker.py"
            worker.parent.mkdir()
            worker.write_text("print('worker started')", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-c", bootstrap, "--", "--runtime-path", str(worker)],
                env=dict(os.environ, PYTHONIOENCODING="cp1252:strict"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=30,
            )
        lines = result.stdout.decode("cp1252").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn(r"\u5171\u4eab folder", lines[0])
        self.assertEqual(lines[1], "worker started")

    def test_logging_escapes_only_when_needed(self):
        for encoding, expected in (("cp1252", r"\u6d4b\u8bd5"), ("utf-8", "测试")):
            with self.subTest(encoding=encoding):
                with io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors="strict") as stream:
                    with patch.object(sys, "stdout", stream):
                        log("NODE RENDER COMPLETE:", Path("测试"))
                    stream.seek(0)
                    self.assertEqual(stream.read(), "NODE RENDER COMPLETE: " + expected + "\n")

    def test_non_encoding_errors_are_not_swallowed(self):
        with patch("builtins.print", side_effect=OSError("output disconnected")):
            with self.assertRaisesRegex(OSError, "output disconnected"):
                log("NODE RENDER:", "测试")
