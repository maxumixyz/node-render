"""Structural completeness checks for Blender's native scanline EXR outputs."""

from io import BytesIO
import os
from pathlib import Path
import struct

from exr_zip import EXRCorruptError, EXRUnsupportedError, _read, _string


_BLOCK_ROWS = {0: 1, 1: 1, 2: 1, 3: 16, 4: 32, 5: 16, 6: 32, 7: 32,
               8: 32, 9: 256, 10: 256, 11: 32}
_PIXEL_BYTES = {0: 4, 1: 2, 2: 4}


def _samples(low, high, step):
    return max(0, high // step - ((low + step - 1) // step) + 1)


def inspect(path):
    """Verify the complete container without claiming to decode its codec payload."""
    path = Path(path)
    with path.open('rb') as source:
        magic, version = struct.unpack('<II', _read(source, 8))
        if magic != 20000630:
            raise EXRCorruptError('invalid file signature')
        if version & 255 != 2 or version & ~0x4ff:
            raise EXRUnsupportedError('native validation expects a single-part scanline image')
        values, kinds = {}, {}
        while True:
            name = _string(source)
            if not name:
                break
            if name in values:
                raise EXRCorruptError('duplicate native EXR header attribute')
            kind = _string(source)
            size, = struct.unpack('<i', _read(source, 4))
            if size < 0 or not kind:
                raise EXRCorruptError('invalid native EXR attribute')
            if size > 16 * 1024 * 1024:
                raise EXRUnsupportedError('native EXR attribute exceeds 16 MiB')
            values[name], kinds[name] = _read(source, size), kind
        for name, kind, size in ((b'channels', b'chlist', None),
                                 (b'compression', b'compression', 1),
                                 (b'dataWindow', b'box2i', 16),
                                 (b'lineOrder', b'lineOrder', 1)):
            if name not in values or kinds[name] != kind or (size is not None and len(values[name]) != size):
                raise EXRCorruptError('missing or malformed native EXR attribute: ' + name.decode())
        if b'type' in values and values[b'type'] != b'scanlineimage':
            raise EXRUnsupportedError('native validation expects a regular scanline image')
        codec = values[b'compression'][0]
        if codec not in _BLOCK_ROWS:
            raise EXRUnsupportedError('unknown native EXR compression: ' + str(codec))
        if values[b'lineOrder'] not in (b'\0', b'\1'):
            raise EXRUnsupportedError('native scanline order must be increasing or decreasing Y')
        left, top, right, bottom = struct.unpack('<4i', values[b'dataWindow'])
        if right < left or bottom < top:
            raise EXRCorruptError('empty or reversed native EXR data window')
        width, height = right - left + 1, bottom - top + 1
        channel_reader = BytesIO(values[b'channels'])
        channels = []
        names = set()
        while True:
            name = _string(channel_reader)
            if not name:
                break
            if name in names:
                raise EXRCorruptError('duplicate native EXR channel')
            names.add(name)
            pixel_type, unused, x_sampling, y_sampling = struct.unpack('<i4sii', _read(channel_reader, 16))
            if pixel_type not in _PIXEL_BYTES or x_sampling < 1 or y_sampling < 1:
                raise EXRCorruptError('invalid native EXR channel definition')
            channels.append((name.decode('utf-8', errors='replace'), pixel_type, x_sampling, y_sampling))
        if not channels or channel_reader.tell() != len(values[b'channels']):
            raise EXRCorruptError('empty or malformed native EXR channel list')
        block_rows = _BLOCK_ROWS[codec]
        block_count = (height + block_rows - 1) // block_rows
        if b'chunkCount' in values:
            value = values[b'chunkCount']
            if kinds[b'chunkCount'] != b'int' or len(value) != 4 or struct.unpack('<i', value)[0] != block_count:
                raise EXRCorruptError('native EXR chunk count does not match its data window')
        table_start = source.tell()
        source.seek(0, os.SEEK_END)
        file_size = source.tell()
        table_end = table_start + block_count * 8
        if table_end > file_size:
            raise EXRCorruptError('truncated native EXR scanline offset table')
        source.seek(table_start)
        offsets = struct.unpack('<' + 'Q' * block_count, _read(source, block_count * 8))
        if any(offset == 0 for offset in offsets):
            raise EXRCorruptError('an unwritten native EXR offset remains; the image save did not finish')
        if len(offsets) != len(set(offsets)):
            raise EXRCorruptError('duplicate native EXR scanline offsets')
        blocks = []
        for index, offset in enumerate(offsets):
            if offset < table_end or offset + 8 > file_size:
                raise EXRCorruptError('native EXR scanline offset points outside pixel data')
            source.seek(offset)
            y, packed_size = struct.unpack('<ii', _read(source, 8))
            expected = top + index * block_rows
            if y != expected:
                raise EXRCorruptError(f'native EXR offset {index} points to row {y}, expected {expected}')
            last_y = min(bottom, y + block_rows - 1)
            raw_size = sum(_samples(left, right, xs) * _samples(y, last_y, ys) * _PIXEL_BYTES[pixel]
                           for _, pixel, xs, ys in channels)
            if packed_size < 0 or packed_size > raw_size or (raw_size > 0 and packed_size == 0):
                raise EXRCorruptError('invalid native EXR pixel block byte count')
            if codec == 0 and packed_size != raw_size:
                raise EXRCorruptError('uncompressed native EXR pixel block has the wrong size')
            end = offset + 8 + packed_size
            if end > file_size:
                raise EXRCorruptError('truncated native EXR pixel data; the image save did not finish')
            blocks.append((offset, end, packed_size))
        previous_end = table_end
        for offset, end, packed_size in sorted(blocks):
            if offset < previous_end:
                raise EXRCorruptError('overlapping native EXR pixel blocks')
            source.seek(offset + 8)
            remaining = packed_size
            while remaining:
                amount = min(remaining, 1024 * 1024)
                _read(source, amount)
                remaining -= amount
            previous_end = end
        return {'dimensions': [width, height], 'data_window': [left, top, right, bottom],
                'channels': [item[0] for item in channels],
                'pixel_types': sorted({item[1] for item in channels}),
                'compression': codec, 'blocks': block_count, 'bytes': file_size,
                'validation': 'exr-container-structure', 'pixel_payload_decoded': False}
