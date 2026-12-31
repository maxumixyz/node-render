from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np


RUNTIME = Path(__file__).resolve().parents[1] / 'addon/node_render/runtime'
sys.path.insert(0, str(RUNTIME))
import exr_container
from exr_zip import EXRCorruptError, EXRUnsupportedError
try:
    import OpenEXR
except ImportError:
    OpenEXR = None


def attribute(name, kind, value):
    return name.encode() + b'\0' + kind.encode() + b'\0' + struct.pack('<i', len(value)) + value


def fixture(path, window=(0, 0, 3, 2), pixel_type=1, decreasing=False, compression=0):
    left, top, right, bottom = window
    width, height = right - left + 1, bottom - top + 1
    definitions = b'value\0' + struct.pack('<i4sii', pixel_type, b'\0' * 4, 1, 1) + b'\0'
    header = struct.pack('<II', 20000630, 2)
    header += attribute('channels', 'chlist', definitions)
    header += attribute('compression', 'compression', bytes([compression]))
    header += attribute('dataWindow', 'box2i', struct.pack('<4i', *window))
    header += attribute('lineOrder', 'lineOrder', bytes([int(decreasing)])) + b'\0'
    rows = exr_container._BLOCK_ROWS[compression]
    blocks = []
    for y in range(top, bottom + 1, rows):
        count = min(rows, bottom - y + 1) * width * {0: 4, 1: 2, 2: 4}[pixel_type]
        payload = bytes(count) if compression == 0 else b'\1' * max(1, count // 2)
        blocks.append(struct.pack('<ii', y, len(payload)) + payload)
    order = list(range(len(blocks)))
    if decreasing:
        order.reverse()
    offsets = [0] * len(blocks)
    position = len(header) + len(blocks) * 8
    for index in order:
        offsets[index] = position
        position += len(blocks[index])
    path.write_bytes(header + struct.pack('<' + 'Q' * len(offsets), *offsets) + b''.join(blocks[i] for i in order))
    return len(header), offsets


class NativeContainerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'native.exr'
        self.table, self.offsets = fixture(self.path)

    def mutate(self, offset, data):
        value = bytearray(self.path.read_bytes())
        value[offset:offset + len(data)] = data
        self.path.write_bytes(value)

    def test_half_float_uint_and_cropped_window(self):
        for pixel_type in (0, 1, 2):
            for window in ((0, 0, 3, 2), (-2, -3, 1, 4), (3, 8, 6, 10)):
                for decreasing in (False, True):
                    with self.subTest(pixel=pixel_type, window=window, decreasing=decreasing):
                        fixture(self.path, window, pixel_type, decreasing)
                        result = exr_container.inspect(self.path)
                        self.assertEqual(result['pixel_types'], [pixel_type])
                        self.assertEqual(result['data_window'], list(window))
                        self.assertFalse(result['pixel_payload_decoded'])

    def test_unwritten_and_truncated_outputs_are_rejected(self):
        original = self.path.read_bytes()
        for value in (0, 8, len(original) + 1):
            with self.subTest(value=value):
                self.path.write_bytes(original)
                self.mutate(self.table, struct.pack('<Q', value))
                with self.assertRaises(EXRCorruptError):
                    exr_container.inspect(self.path)
        self.path.write_bytes(original[:-1])
        with self.assertRaisesRegex(EXRCorruptError, 'truncated.*save did not finish'):
            exr_container.inspect(self.path)

    def test_duplicate_and_wrong_y_offsets(self):
        original = self.path.read_bytes()
        self.mutate(self.table + 8, struct.pack('<Q', self.offsets[0]))
        with self.assertRaisesRegex(EXRCorruptError, 'duplicate.*offsets'):
            exr_container.inspect(self.path)
        self.path.write_bytes(original)
        self.mutate(self.table, struct.pack('<QQ', self.offsets[1], self.offsets[0]))
        with self.assertRaisesRegex(EXRCorruptError, 'expected 0'):
            exr_container.inspect(self.path)

    def test_negative_and_excessive_block_sizes(self):
        original = self.path.read_bytes()
        for size in (-1, 0, 7, 9, 2**31 - 1):
            with self.subTest(size=size):
                self.path.write_bytes(original)
                self.mutate(self.offsets[0] + 4, struct.pack('<i', size))
                with self.assertRaises(EXRCorruptError):
                    exr_container.inspect(self.path)

    def test_overlapping_blocks(self):
        self.mutate(self.offsets[0] + 8, struct.pack('<ii', 1, 8))
        self.mutate(self.table + 8, struct.pack('<Q', self.offsets[0] + 8))
        with self.assertRaisesRegex(EXRCorruptError, 'overlapping'):
            exr_container.inspect(self.path)

    def test_opaque_codec_check_does_not_claim_decode(self):
        fixture(self.path, compression=4)
        result = exr_container.inspect(self.path)
        self.assertEqual(result['validation'], 'exr-container-structure')
        self.assertFalse(result['pixel_payload_decoded'])

    def test_tiled_multipart_deep_are_not_misparsed(self):
        for flag in (0x200, 0x800, 0x1000):
            with self.subTest(flag=flag):
                self.mutate(4, struct.pack('<I', flag | 2))
                with self.assertRaises(EXRUnsupportedError):
                    exr_container.inspect(self.path)


@unittest.skipIf(OpenEXR is None, 'Independent OpenEXR Python bindings are not installed')
class IndependentNativeContainerTests(unittest.TestCase):
    def test_all_native_codecs_and_half_channels(self):
        codecs = [OpenEXR.NO_COMPRESSION, OpenEXR.RLE_COMPRESSION, OpenEXR.ZIPS_COMPRESSION,
                  OpenEXR.ZIP_COMPRESSION, OpenEXR.PIZ_COMPRESSION, OpenEXR.PXR24_COMPRESSION,
                  OpenEXR.B44_COMPRESSION, OpenEXR.B44A_COMPRESSION, OpenEXR.DWAA_COMPRESSION,
                  OpenEXR.DWAB_COMPRESSION]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'native.exr'
            values = np.arange(34 * 19, dtype=np.float16).reshape(34, 19) / np.float16(1024)
            for codec in codecs:
                with self.subTest(codec=codec):
                    OpenEXR.File({'compression': codec}, {'Main.Combined.R': values}).write(str(path))
                    result = exr_container.inspect(path)
                    self.assertEqual(result['dimensions'], [19, 34])
                    self.assertEqual(result['pixel_types'], [1])
                    self.assertFalse(result['pixel_payload_decoded'])


if __name__ == '__main__':
    unittest.main()
