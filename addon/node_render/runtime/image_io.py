"""Save render results locally and validate decoded images before publication."""

from pathlib import Path
import os
import struct
import time
import zlib

import exr
from nr_log import log
import exr_container
import exr_zip


class RenderSaveError(RuntimeError):
    pass


def _png_complete(path):
    with Path(path).open('rb') as stream:
        if stream.read(8) != b'\x89PNG\r\n\x1a\n':
            raise ValueError('Invalid PNG signature')
        have_header = have_data = False
        while True:
            header = stream.read(8)
            if len(header) != 8:
                raise ValueError('Incomplete PNG: missing image end')
            length, kind = struct.unpack('>I4s', header)
            if length > 0x7fffffff:
                raise ValueError('Invalid PNG chunk length')
            crc, remaining = zlib.crc32(kind), length
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError('Incomplete PNG image data')
                crc = zlib.crc32(block, crc)
                remaining -= len(block)
            checksum = stream.read(4)
            if len(checksum) != 4 or struct.unpack('>I', checksum)[0] != crc & 0xffffffff:
                raise ValueError('PNG chunk checksum mismatch')
            if not have_header and (kind != b'IHDR' or length != 13):
                raise ValueError('PNG image header is missing')
            have_header = True
            have_data = have_data or kind == b'IDAT'
            if kind == b'IEND':
                if length or not have_data or stream.read(1):
                    raise ValueError('Invalid PNG image end')
                return


def validate_image(path):
    """Check file integrity without changing color, passes or the active Render Result."""
    import bpy
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError('Rendered image is missing or empty: ' + str(path))
    if path.suffix.lower() == '.png':
        _png_complete(path)
    if path.suffix.lower() in {'.jpg', '.jpeg'}:
        with path.open('rb') as stream:
            if stream.read(2) != b'\xff\xd8':
                raise ValueError('Invalid JPEG signature')
            stream.seek(-2, os.SEEK_END)
            if stream.read(2) != b'\xff\xd9':
                raise ValueError('Incomplete JPEG image')
    container = None
    if path.suffix.lower() == '.exr':
        container = exr_container.inspect(path)
        try:
            exr_zip.scan(path, lambda data, channels: None)
            container.update(validation='exr-container-and-zip-pixel-decode', pixel_payload_decoded=True)
        except exr_zip.EXRUnsupportedError:
            pass
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        if container and image.type == 'MULTILAYER':
            return container
        if width < 1 or height < 1 or len(image.pixels) < 4:
            raise ValueError('Blender could not decode the saved image: ' + str(path))
        # Accessing the buffer forces lazy file decoding; do not copy a full 4K frame.
        tuple(image.pixels[:4])
        tuple(image.pixels[-4:])
        return {'dimensions': [width, height], 'bytes': path.stat().st_size,
                'validation': 'native-decoder' + ('-and-png-crc' if path.suffix.lower() == '.png' else '')}
    finally:
        bpy.data.images.remove(image)


def save_result(scene, destination, validator=validate_image, attempts=2):
    """Retry file encoding from the existing Render Result, never re-render samples."""
    import bpy
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    failures, save_seconds, validation_seconds = [], 0.0, 0.0
    for index in range(attempts):
        try:
            started = time.monotonic()
            try:
                bpy.data.images['Render Result'].save_render(str(destination), scene=scene)
            finally:
                save_seconds += time.monotonic() - started
            started = time.monotonic()
            try:
                metadata = validator(destination)
                with destination.open('r+b') as stream:
                    os.fsync(stream.fileno())
            finally:
                validation_seconds += time.monotonic() - started
            return {'metadata': metadata, 'save_attempts': index + 1,
                    'save_seconds': save_seconds, 'validation_seconds': validation_seconds}
        except (exr.NonFinitePassError, exr_zip.EXRUnsupportedError):
            raise
        except (OSError, ValueError, RuntimeError) as error:
            failures.append(str(error))
            if index + 1 < attempts:
                log('NODE RENDER SAVE: local image validation failed; saving the existing render again: ' +
                      str(error))
    raise RenderSaveError('Local render output could not be saved and validated after ' + str(attempts) +
                          ' attempts: ' + str(destination) + '. ' + '; '.join(failures))
