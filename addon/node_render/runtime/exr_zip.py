"""Streaming transforms for our 32-bit, single-part ZIP scanline EXRs."""

from io import BytesIO
import os
from pathlib import Path
import struct
import uuid
import zlib

import numpy as np


class EXRCorruptError(ValueError):
    def __init__(self, detail):
        super().__init__('EXR is incomplete or damaged: ' + detail)


class EXRUnsupportedError(ValueError):
    def __init__(self, detail):
        super().__init__('EXR layout is not supported for sample merging: ' + detail)


def _read(stream, count):
    value = stream.read(count)
    if len(value) != count:
        raise EXRCorruptError(f'truncated data (expected {count} bytes, found {len(value)})')
    return value


def _string(stream):
    value = bytearray()
    while len(value) <= 255:
        char = _read(stream, 1)
        if char == b'\0':
            return bytes(value)
        value += char
    raise EXRCorruptError('attribute or channel name exceeds 255 bytes')


def _header(stream):
    prefix = _read(stream, 8)
    magic, version = struct.unpack('<II', prefix)
    if magic != 20000630:
        raise EXRCorruptError('invalid file signature')
    if version & 255 != 2 or version & ~0x4ff:
        raise EXRUnsupportedError('expected a single-part scanline image')
    attributes = []
    values = {}
    kinds = {}
    while True:
        name = _string(stream)
        if not name:
            break
        if name in values:
            raise EXRCorruptError('duplicate header attribute: ' + name.decode('utf-8', errors='replace'))
        kind = _string(stream)
        if not kind:
            raise EXRCorruptError('empty attribute type')
        size, = struct.unpack('<i', _read(stream, 4))
        if size < 0:
            raise EXRCorruptError('negative attribute size')
        if size > 16 * 1024 * 1024:
            raise EXRUnsupportedError('header attribute exceeds 16 MiB')
        value = _read(stream, size)
        values[name], kinds[name] = value, kind
        attributes.append((name, kind, value))
    for name, kind, size in ((b'channels', b'chlist', None),
                             (b'compression', b'compression', 1),
                             (b'dataWindow', b'box2i', 16),
                             (b'lineOrder', b'lineOrder', 1)):
        if name not in values or kinds[name] != kind or (size is not None and len(values[name]) != size):
            raise EXRCorruptError('missing or malformed header attribute: ' + name.decode())
    if b'type' in values and values[b'type'] != b'scanlineimage':
        raise EXRUnsupportedError('expected a regular scanline image')
    if values[b'compression'] not in (b'\0', b'\2', b'\3'):
        raise EXRUnsupportedError('expected ZIP, ZIPS, or uncompressed pixels')
    if values[b'lineOrder'] not in (b'\0', b'\1'):
        raise EXRUnsupportedError('scanline images require increasing or decreasing Y order')
    left, bottom, right, top = struct.unpack('<4i', values[b'dataWindow'])
    if right < left or top < bottom:
        raise EXRCorruptError('empty or reversed data window')
    if left or bottom:
        raise EXRUnsupportedError('sample merging requires a data window starting at (0, 0)')
    width, height = right + 1, top + 1
    source = BytesIO(values[b'channels'])
    channels = []
    while True:
        name = _string(source)
        if not name:
            break
        definition = _read(source, 16)
        pixel_type, _, x_sampling, y_sampling = struct.unpack('<i4sii', definition)
        if pixel_type not in (0, 1, 2) or x_sampling < 1 or y_sampling < 1:
            raise EXRCorruptError('invalid channel definition')
        if pixel_type != 2 or x_sampling != 1 or y_sampling != 1:
            raise EXRUnsupportedError('sample merging requires unsubsampled 32-bit float channels')
        try:
            decoded_name = name.decode('utf-8')
        except UnicodeDecodeError as error:
            raise EXRUnsupportedError('channel name is not UTF-8') from error
        channels.append((decoded_name, definition))
    if source.tell() != len(values[b'channels']):
        raise EXRCorruptError('unexpected bytes after channel list')
    if not channels or len({name for name, _ in channels}) != len(channels):
        raise EXRCorruptError('empty or duplicate channel list')
    rows = 16 if values[b'compression'] == b'\3' else 1
    if b'chunkCount' in values:
        value = values[b'chunkCount']
        if kinds[b'chunkCount'] != b'int' or len(value) != 4 or struct.unpack('<i', value)[0] != (height + rows - 1) // rows:
            raise EXRCorruptError('chunk count does not match the data window')
    return prefix, attributes, channels, width, height, rows, values[b'compression']


def _decode(packed, raw_size):
    if len(packed) == raw_size:
        return packed
    if len(packed) > raw_size:
        raise EXRCorruptError('ZIP block is larger than its uncompressed pixels')
    decoder = zlib.decompressobj()
    try:
        data = decoder.decompress(packed, raw_size + 1)
    except zlib.error as error:
        raise EXRCorruptError('invalid ZIP stream: ' + str(error)) from error
    if len(data) != raw_size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise EXRCorruptError('truncated, oversized, or trailing ZIP data')
    encoded = np.frombuffer(data, dtype=np.uint8)
    predicted = np.empty(raw_size, dtype=np.uint8)
    predicted[0] = encoded[0]
    predicted[1:] = np.cumsum(encoded[1:].astype(np.uint32) - np.uint32(128), dtype=np.uint32) + np.uint32(encoded[0])
    result = np.empty(raw_size, dtype=np.uint8)
    midpoint = (raw_size + 1) // 2
    result[0::2] = predicted[:midpoint]
    result[1::2] = predicted[midpoint:]
    return result.tobytes()


def _encode(raw, compression):
    if compression == b'\0':
        return raw
    original = np.frombuffer(raw, dtype=np.uint8)
    reordered = np.concatenate((original[0::2], original[1::2]))
    encoded = np.empty_like(reordered)
    encoded[0] = reordered[0]
    encoded[1:] = reordered[1:] - reordered[:-1] + np.uint8(128)
    packed = zlib.compress(encoded.tobytes())
    return packed if len(packed) < len(raw) else raw


def _blocks(reader, channels, width, height, block_rows, compression=b'\3'):
    count = (height + block_rows - 1) // block_rows
    table_start = reader.tell()
    reader.seek(0, os.SEEK_END)
    file_size = reader.tell()
    reader.seek(table_start)
    table_end = table_start + count * 8
    if table_end > file_size:
        raise EXRCorruptError('truncated scanline offset table')
    offsets = struct.unpack('<' + 'Q' * count, _read(reader, count * 8))
    if any(offset == 0 for offset in offsets):
        raise EXRCorruptError('an unwritten scanline offset remains; the image save did not finish')
    if len(set(offsets)) != len(offsets):
        raise EXRCorruptError('multiple scanline blocks share the same offset')
    blocks = []
    for index, offset in enumerate(offsets):
        if offset < table_end or offset + 8 > file_size:
            raise EXRCorruptError(f'scanline block {index} points outside the pixel data')
        reader.seek(offset)
        y, size = struct.unpack('<ii', _read(reader, 8))
        expected_y = index * block_rows
        if y != expected_y:
            raise EXRCorruptError(f'scanline offset {index} points to row {y}, expected {expected_y}')
        rows = min(block_rows, height - y)
        raw_size = rows * len(channels) * width * 4
        if size <= 0 or size > raw_size or (compression == b'\0' and size != raw_size):
            raise EXRCorruptError(f'invalid byte count in scanline block at row {y}')
        if offset + 8 + size > file_size:
            raise EXRCorruptError(f'truncated pixel data at row {y}; the image save did not finish')
        blocks.append((offset, offset + 8 + size, y, size, rows, raw_size))
    previous_end = table_end
    for offset, end, y, _, _, _ in sorted(blocks):
        if offset < previous_end:
            raise EXRCorruptError(f'overlapping scanline blocks at row {y}')
        previous_end = end
    for offset, _, y, size, rows, raw_size in blocks:
        reader.seek(offset + 8)
        raw = _decode(_read(reader, size), raw_size)
        yield y, np.frombuffer(raw, dtype='<f4').reshape(rows, len(channels), width).copy()


def scan(source, operation):
    with Path(source).open('rb') as reader:
        _, _, channels, width, height, block_rows, compression = _header(reader)
        names = [name for name, _ in channels]
        for _, data in _blocks(reader, channels, width, height, block_rows, compression):
            operation(data, names)


def transform(source, destination, operation=None, drop_channels=(), keep_channels=None):
    source, destination = Path(source), Path(destination)
    temporary = destination.with_name(destination.name + '.' + uuid.uuid4().hex + '.tmp')
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with source.open('rb') as reader, temporary.open('xb') as writer:
            prefix, attributes, channels, width, height, block_rows, compression = _header(reader)
            count = (height + block_rows - 1) // block_rows
            names = [name for name, _ in channels]
            selected = set(names if keep_channels is None else keep_channels)
            if selected - set(names):
                raise ValueError('Required EXR channels are missing: ' + ', '.join(sorted(selected - set(names))))
            projection = [index for index, name in enumerate(names) if name in selected]
            selected_names = [names[index] for index in projection]
            dropping = set(drop_channels)
            keep = [index for index, name in enumerate(selected_names) if name not in dropping]
            if not keep:
                raise ValueError('Cannot remove every EXR channel')
            channel_header = b''.join(name.encode('utf-8') + b'\0' + definition for name, definition in channels
                                      if name in selected and name not in dropping) + b'\0'
            writer.write(prefix)
            for name, kind, value in attributes:
                value = channel_header if name == b'channels' else b'\0' if name == b'lineOrder' else value
                writer.write(name + b'\0' + kind + b'\0' + struct.pack('<I', len(value)) + value)
            writer.write(b'\0')
            table = writer.tell()
            writer.write(b'\0' * (count * 8))
            new_offsets = []
            for y, data in _blocks(reader, channels, width, height, block_rows, compression):
                if len(projection) != len(names):
                    data = data[:, projection, :]
                if operation is not None:
                    operation(data, selected_names)
                if dropping:
                    data = data[:, keep, :]
                packed = _encode(np.ascontiguousarray(data, dtype='<f4').tobytes(), compression)
                new_offsets.append(writer.tell())
                writer.write(struct.pack('<iI', y, len(packed)))
                writer.write(packed)
            writer.seek(table)
            writer.write(struct.pack('<' + 'Q' * count, *new_offsets))
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def safe_divide_even_color(numerator, denominator):
    result = np.zeros_like(numerator)
    np.divide(numerator, denominator, out=result, where=denominator != 0)
    x, y, z = (denominator[..., index] == 0 for index in range(3))
    result[x & y, 0] = result[x & y, 2]
    result[x & y, 1] = result[x & y, 2]
    result[x & ~y & z, 0] = result[x & ~y & z, 1]
    result[x & ~y & z, 2] = result[x & ~y & z, 1]
    result[x & ~y & ~z, 0] = .5 * (result[x & ~y & ~z, 1] + result[x & ~y & ~z, 2])
    result[~x & y & z, 1] = result[~x & y & z, 0]
    result[~x & y & z, 2] = result[~x & y & z, 0]
    result[~x & y & ~z, 1] = .5 * (result[~x & y & ~z, 0] + result[~x & y & ~z, 2])
    result[~x & ~y & z, 2] = .5 * (result[~x & ~y & z, 0] + result[~x & ~y & z, 1])
    return result


def light_transform(direction):
    if direction not in {'multiply', 'divide'}:
        raise ValueError('Invalid light-pass transformation')

    def apply(data, names):
        lookup = {name: index for index, name in enumerate(names)}
        groups = set()
        for name in names:
            pieces = name.rsplit('.', 2)
            if len(pieces) == 3 and pieces[1] in {'DiffDir', 'DiffInd', 'GlossDir', 'GlossInd', 'TransDir', 'TransInd'}:
                groups.add((pieces[0], pieces[1]))
        for layer, name in groups:
            color = name[:-3] + 'Col'
            light_channels = [lookup[layer + '.' + name + '.' + component] for component in 'RGB']
            color_channels = [lookup[layer + '.' + color + '.' + component] for component in 'RGB']
            light = np.moveaxis(data[:, light_channels, :], 1, -1)
            albedo = np.moveaxis(data[:, color_channels, :], 1, -1)
            with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
                result = light * albedo if direction == 'multiply' else safe_divide_even_color(light, albedo)
            if not np.isfinite(result).all():
                raise ValueError('Non-finite required light pass after ' + direction + ': ' + layer + '.' + name)
            data[:, light_channels, :] = np.moveaxis(result, -1, 1)
    return apply
