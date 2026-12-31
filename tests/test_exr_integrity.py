import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('integrity_exr_zip', ROOT / 'addon/node_render/runtime/exr_zip.py')
exr_zip = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exr_zip)

try:
    import OpenEXR
except ImportError:
    OpenEXR = None


def attribute(name, kind, value):
    return name.encode() + b'\0' + kind.encode() + b'\0' + struct.pack('<i', len(value)) + value


def encoded_zip(raw):
    values = list(raw[::2] + raw[1::2])
    predicted = bytes([values[0]] + [(values[i] - values[i - 1] + 128) % 256 for i in range(1, len(values))])
    packed = zlib.compress(predicted)
    return packed if len(packed) < len(raw) else raw


def fixture(path, data, compression=0, decreasing=False, extras=()):
    data = np.asarray(data, dtype='<f4')
    height, count, width = data.shape
    names = ['channel' + str(index) for index in range(count)]
    definitions = b''.join(name.encode() + b'\0' + struct.pack('<i4sii', 2, b'\0' * 4, 1, 1)
                           for name in names) + b'\0'
    window = struct.pack('<4i', 0, 0, width - 1, height - 1)
    header = struct.pack('<II', 20000630, 2)
    for name, kind, value in [
        ('channels', 'chlist', definitions),
        ('compression', 'compression', bytes([compression])),
        ('dataWindow', 'box2i', window),
        ('displayWindow', 'box2i', window),
        ('lineOrder', 'lineOrder', bytes([int(decreasing)])),
        ('pixelAspectRatio', 'float', struct.pack('<f', 1.0)),
        ('screenWindowCenter', 'v2f', struct.pack('<2f', 0.0, 0.0)),
        ('screenWindowWidth', 'float', struct.pack('<f', 1.0)),
    ] + list(extras):
        header += attribute(name, kind, value)
    header += b'\0'
    rows = 16 if compression == 3 else 1
    blocks = []
    for y in range(0, height, rows):
        raw = data[y:y + rows].tobytes()
        packed = raw if compression == 0 else encoded_zip(raw)
        blocks.append(struct.pack('<ii', y, len(packed)) + packed)
    order = list(range(len(blocks)))
    if decreasing:
        order.reverse()
    offsets = [0] * len(blocks)
    position = len(header) + 8 * len(blocks)
    for index in order:
        offsets[index] = position
        position += len(blocks[index])
    path.write_bytes(header + struct.pack('<' + 'Q' * len(offsets), *offsets)
                     + b''.join(blocks[index] for index in order))
    return len(header), offsets, names


def read_pixels(path):
    result = []
    exr_zip.scan(path, lambda block, names: result.append(block))
    return np.concatenate(result)


class EXRIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'image.exr'
        self.data = np.arange(24, dtype=np.float32).reshape(3, 1, 8)
        self.table, self.offsets, self.names = fixture(self.path, self.data)

    def mutate(self, offset, value):
        data = bytearray(self.path.read_bytes())
        data[offset:offset + len(value)] = value
        self.path.write_bytes(data)

    def invalid(self, pattern):
        with self.assertRaisesRegex(exr_zip.EXRCorruptError, pattern):
            read_pixels(self.path)

    def test_increasing_and_decreasing_physical_layouts(self):
        for compression in (0, 2, 3):
            for decreasing in (False, True):
                with self.subTest(compression=compression, decreasing=decreasing):
                    data = np.arange(19 * 2 * 11, dtype=np.float32).reshape(19, 2, 11)
                    fixture(self.path, data, compression, decreasing)
                    np.testing.assert_array_equal(read_pixels(self.path), data)

    def test_zip_raw_fallback_keeps_pixels(self):
        values = np.array([0x3f800001, 0x3f902002, 0x3fb04003, 0x3ff08004], dtype='<u4').view('<f4')
        for compression in (2, 3):
            with self.subTest(compression=compression):
                data = values.reshape(1, 1, 4)
                fixture(self.path, data, compression)
                np.testing.assert_array_equal(read_pixels(self.path), data)

    def test_transformed_decreasing_input_is_normalized_without_flipping(self):
        fixture(self.path, self.data, 3, decreasing=True)
        destination = self.path.with_name('transformed.exr')
        exr_zip.transform(self.path, destination, lambda data, names: data.__imul__(2))
        np.testing.assert_array_equal(read_pixels(destination), self.data * 2)
        with destination.open('rb') as source:
            _, attributes, _, _, _, _, _ = exr_zip._header(source)
        self.assertEqual(dict((name, value) for name, _, value in attributes)[b'lineOrder'], b'\0')

    def test_zero_unwritten_offset_has_actionable_error(self):
        self.mutate(self.table + 8, struct.pack('<Q', 0))
        self.invalid('unwritten.*save did not finish')

    def test_truncated_offset_table(self):
        self.path.write_bytes(self.path.read_bytes()[:self.table + 5])
        self.invalid('truncated scanline offset table')

    def test_header_and_out_of_file_offsets(self):
        original = self.path.read_bytes()
        for offset in (8, self.table, len(original) - 4, len(original) + 1, 2**63):
            with self.subTest(offset=offset):
                self.path.write_bytes(original)
                self.mutate(self.table, struct.pack('<Q', offset))
                self.invalid('outside the pixel data')

    def test_duplicate_offsets(self):
        self.mutate(self.table + 8, struct.pack('<Q', self.offsets[0]))
        self.invalid('share the same offset')

    def test_offset_entries_are_logical_y_order(self):
        self.mutate(self.table, struct.pack('<QQ', self.offsets[1], self.offsets[0]))
        self.invalid('row 1, expected 0')

    def test_bad_chunk_y(self):
        self.mutate(self.offsets[1], struct.pack('<i', 99))
        self.invalid('row 99, expected 1')

    def test_nonpositive_or_excessive_pixel_sizes(self):
        original = self.path.read_bytes()
        for size in (-1, 0, 31, 33, 2**31 - 1):
            with self.subTest(size=size):
                self.path.write_bytes(original)
                self.mutate(self.offsets[0] + 4, struct.pack('<i', size))
                self.invalid('invalid byte count')

    def test_truncated_payload(self):
        self.path.write_bytes(self.path.read_bytes()[:-1])
        self.invalid('truncated pixel data.*save did not finish')

    def test_overlapping_blocks(self):
        self.mutate(self.offsets[0] + 8, struct.pack('<ii', 1, 32))
        self.mutate(self.table + 8, struct.pack('<Q', self.offsets[0] + 8))
        self.invalid('overlapping scanline blocks')

    def test_zip_invalid_checksum_is_corruption(self):
        self.table, offsets, _ = fixture(self.path, np.ones((16, 1, 32), dtype=np.float32), 3)
        raw = self.path.read_bytes()
        self.path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 255]))
        self.invalid('invalid ZIP stream')

    def test_zip_incomplete_stream_and_trailing_data(self):
        for kind in ('truncated', 'trailing'):
            with self.subTest(kind=kind):
                _, offsets, _ = fixture(self.path, np.ones((16, 1, 32), dtype=np.float32), 3)
                raw = bytearray(self.path.read_bytes())
                size = struct.unpack_from('<i', raw, offsets[0] + 4)[0]
                if kind == 'truncated':
                    raw = raw[:-2]
                    struct.pack_into('<i', raw, offsets[0] + 4, size - 2)
                else:
                    raw.extend(b'!')
                    struct.pack_into('<i', raw, offsets[0] + 4, size + 1)
                self.path.write_bytes(raw)
                self.invalid('truncated, oversized, or trailing ZIP data')

    def test_duplicate_and_malformed_header_attributes(self):
        fixture(self.path, self.data, extras=[('compression', 'compression', b'\0')])
        self.invalid('duplicate header attribute')
        fixture(self.path, self.data)
        raw = self.path.read_bytes()
        self.path.write_bytes(raw.replace(b'dataWindow\0box2i\0', b'dataWindow\0wrong\0'))
        self.invalid('malformed header attribute: dataWindow')

    def test_unsupported_layout_is_not_reported_as_corruption(self):
        original = self.path.read_bytes()
        for flags in (0x200, 0x800, 0x1000):
            with self.subTest(flags=flags):
                self.path.write_bytes(original)
                self.mutate(4, struct.pack('<I', 2 | flags))
                with self.assertRaisesRegex(exr_zip.EXRUnsupportedError, 'single-part scanline'):
                    read_pixels(self.path)

    def test_valid_nonfinite_data_is_preserved(self):
        data = self.data.copy()
        data[0, 0, 0], data[1, 0, 1] = np.inf, np.nan
        fixture(self.path, data, 3)
        destination = self.path.with_name('data.exr')
        exr_zip.transform(self.path, destination)
        np.testing.assert_array_equal(read_pixels(destination), data)

    def test_failed_transform_preserves_previous_destination_and_source(self):
        self.mutate(self.table + 8, struct.pack('<Q', 0))
        original = self.path.read_bytes()
        destination = self.path.with_name('previous.exr')
        destination.write_bytes(b'previous validated result')
        with self.assertRaises(exr_zip.EXRCorruptError):
            exr_zip.transform(self.path, destination)
        self.assertEqual(destination.read_bytes(), b'previous validated result')
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(sorted(path.name for path in self.path.parent.iterdir()), ['image.exr', 'previous.exr'])


@unittest.skipIf(OpenEXR is None, 'Independent OpenEXR Python bindings are not installed')
class IndependentOpenEXRTests(unittest.TestCase):
    def test_independent_writer_and_reader_for_supported_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            source, destination = Path(directory) / 'input.exr', Path(directory) / 'output.exr'
            data = np.arange(19 * 23, dtype=np.float32).reshape(19, 23)
            for compression in (OpenEXR.NO_COMPRESSION, OpenEXR.ZIPS_COMPRESSION, OpenEXR.ZIP_COMPRESSION):
                for order in (OpenEXR.INCREASING_Y, OpenEXR.DECREASING_Y):
                    with self.subTest(compression=compression, order=order):
                        OpenEXR.File({'compression': compression, 'lineOrder': order}, {'value': data}).write(str(source))
                        np.testing.assert_array_equal(read_pixels(source)[:, 0, :], data)
                        exr_zip.transform(source, destination, lambda pixels, names: pixels.__imul__(0.25))
                        with OpenEXR.File(str(destination), separate_channels=True) as independent:
                            np.testing.assert_array_equal(independent.channels()['value'].pixels, data * 0.25)
                        del independent  # Release the native Windows file handle before replacing the path.


if __name__ == '__main__':
    unittest.main()
