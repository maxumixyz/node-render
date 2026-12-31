"""Validate Cycles sample metadata without altering EXR pixel offsets."""

from pathlib import Path
import math
import re
import struct
import tempfile


_DURATION = re.compile(r'^(?:(\d+):)?([0-5]?\d):([0-5]?\d)(?:\.(\d{1,6}))?$')
_TIME_FIELDS = {'render_time': 'render_seconds', 'total_time': 'total_seconds',
                'synchronization_time': 'synchronization_seconds'}


def parse_duration(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    match = _DURATION.fullmatch(value.strip())
    if match is None:
        return None
    hours, minutes, seconds, fraction = match.groups()
    result = int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
    if fraction:
        result += int(fraction) / 10 ** len(fraction)
    return result if math.isfinite(result) else None


def timing_summary(fields, layers):
    values, issues = {}, []
    for layer in sorted(layers):
        raw = fields.get(layer, {})
        current = {target: parse_duration(raw.get(source)) for source, target in _TIME_FIELDS.items()}
        current['raw'] = raw
        values[layer] = current
        missing = [target for target in _TIME_FIELDS.values() if current[target] is None]
        if missing:
            issues.append('Missing or invalid Cycles timing metadata for ' + layer)
            continue
        if current['render_seconds'] > current['total_seconds'] + .02:
            issues.append('Inconsistent Cycles timing metadata for ' + layer)
        if abs(current['total_seconds'] - current['render_seconds'] - current['synchronization_seconds']) > .031:
            issues.append('Inconsistent synchronization metadata for ' + layer)
        if current['render_seconds'] == 0:
            issues.append('Cycles render time is below the 0.01-second metadata resolution for ' + layer)
    sums = {}
    for target in _TIME_FIELDS.values():
        sums[target] = sum(value[target] for value in values.values()) if values and all(value[target] is not None for value in values.values()) else None
    quantization = .01 * len(values)
    enough_resolution = sums['render_seconds'] is not None and sums['render_seconds'] >= quantization * 10
    reason = '; '.join(issues)
    if not reason and not enough_resolution:
        reason = 'Cycles timing metadata is too coarsely quantized for a reliable rate'
    return {
        'source': 'cycles-exr', 'available': bool(values) and not issues,
        'usable_for_rates': bool(values) and not issues and enough_resolution,
        'reason': reason or None, 'quantization_seconds': .01,
        'aggregate_quantization_seconds': quantization, 'layers': values,
        **sums,
    }


def _string(stream):
    value = bytearray()
    while True:
        char = stream.read(1)
        if not char:
            raise ValueError("Truncated EXR header")
        if char == b"\0":
            return bytes(value)
        value.extend(char)
        if len(value) > 65536:
            raise ValueError("EXR attribute name exceeds limit")


def _read(stream, length):
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("Truncated EXR attribute")
    return data


def inspect(path, expected=None, total=None, patch=False, dimensions=None):
    edits, counts, channels, timing_fields = [], {}, [], {}
    with Path(path).open("r+b" if patch else "rb") as stream:
        magic, version = struct.unpack("<II", _read(stream, 8))
        if magic != 20000630 or version & ~0x4ff or version & 255 != 2:
            raise ValueError("Expected a single-part, scanline OpenEXR v2")
        window = None
        while True:
            name = _string(stream)
            if not name:
                break
            kind = _string(stream)
            length, = struct.unpack("<I", _read(stream, 4))
            if length > 16 * 1024 * 1024:
                raise ValueError("EXR attribute exceeds limit")
            position = stream.tell()
            raw = _read(stream, length)
            if name == b"dataWindow":
                if kind != b"box2i" or length != 16:
                    raise ValueError("Invalid EXR data window")
                left, bottom, right, top = struct.unpack("<4i", raw)
                window = (right - left + 1, top - bottom + 1)
                if left or bottom:
                    raise ValueError("Cropped EXR cannot enter a full-frame merge")
            if name == b"channels":
                from io import BytesIO
                data = BytesIO(raw)
                while True:
                    channel = _string(data)
                    if not channel:
                        break
                    _read(data, 16)
                    channels.append(channel.decode("utf-8"))
            if name.startswith(b"cycles.") and name.endswith(b".samples"):
                if kind != b"string":
                    raise ValueError("Cycles sample count must be a string")
                count = int(raw.strip(b" \0"))
                layer = name.decode("utf-8")[7:-8]
                if expected is not None and count != expected:
                    if not patch or count != total or len(str(expected)) > length:
                        raise ValueError("Unexpected sample count for layer " + layer)
                    edits.append((position, str(expected).encode().rjust(length, b" ")))
                    count = expected
                if layer in counts or count < 1:
                    raise ValueError("Invalid layer sample metadata")
                counts[layer] = count
            if name.startswith(b'cycles.') and kind == b'string':
                for field in _TIME_FIELDS:
                    suffix = ('.' + field).encode()
                    if name.endswith(suffix):
                        layer = name[7:-len(suffix)].decode('utf-8')
                        timing_fields.setdefault(layer, {})[field] = raw.decode('ascii', errors='replace').strip(' \0')
                        break
        if not counts or not channels or window is None:
            raise ValueError("EXR is missing Cycles layers, channels, or dimensions")
        if any(c.rsplit('.', 2)[-2].startswith(('Debug Sample Count', 'Crypto')) for c in channels if '.' in c):
            raise ValueError("Unsupported sample-count or Cryptomatte channel")
        if dimensions is not None and tuple(dimensions) != window:
            raise ValueError("EXR dimensions do not match the frame plan")
        for position, data in edits:
            stream.seek(position)
            stream.write(data)
        if edits:
            stream.flush()
    return {"dimensions": list(window), "samples": counts, "channels": sorted(channels),
            'timing': timing_summary(timing_fields, counts)}


def validate_intervals(parts, total):
    offset = 0
    for part in sorted(parts, key=lambda p: p["offset"]):
        if type(part["offset"]) is not int or type(part["length"]) is not int:
            raise ValueError("Sample ranges must use integers")
        if part["offset"] != offset or part["length"] < 1:
            raise ValueError("Sample ranges have a gap, overlap, or empty contribution")
        offset += part["length"]
    if offset != total:
        raise ValueError("Merged sample count differs from the requested total")


_LIGHT_FAMILIES = (('diffuse', 'Diff'), ('glossy', 'Gloss'), ('transmission', 'Trans'))
_LIGHT_PASSES = {'DiffDir', 'DiffInd', 'GlossDir', 'GlossInd', 'TransDir', 'TransInd'}
_COLOR_PASSES = _LIGHT_PASSES | {'DiffCol', 'GlossCol', 'TransCol', 'Emit', 'Env',
                               'Environment', 'AO', 'Shadow', 'VolumeDir', 'VolumeInd',
                               'Denoising Albedo'}
_DATA_PASSES = {'Depth', 'Z', 'Normal', 'UV', 'Vector', 'Position', 'IndexOB', 'IndexMA',
                'Denoising Depth'}
_PASS_ALIASES = {'Image': ('Combined',), 'Noisy Image': ('Combined',),
                 'Alpha': ('Combined',), 'Depth': ('Depth', 'Z'),
                 'Env': ('Env', 'Environment')}


class NonFinitePassError(ValueError):
    """A pass required by the requested output contains invalid radiance."""


def output_requirements(scene, denoise=None):
    """Capture the output contract before the worker changes render settings."""
    if denoise is None:
        from postprocess import denoise_settings
        denoise = denoise_settings(scene)
    render = scene.render
    layers = [layer.name for layer in scene.view_layers if layer.use]
    if not layers:
        raise ValueError('There are no enabled view layers for the output')
    compositor = bool(scene.use_nodes and render.use_compositing)
    mode = ('multilayer' if render.image_settings.file_format == 'OPEN_EXR_MULTILAYER'
            else 'compositor' if compositor else 'beauty')
    required = {name: {'Combined'} for name in layers}
    for name, settings in denoise.items():
        if name not in required or not settings['enabled']:
            continue
        if settings['inputs'] in {'RGB_ALBEDO', 'RGB_ALBEDO_NORMAL'}:
            required[name].add('Denoising Albedo')
        if settings['inputs'] == 'RGB_ALBEDO_NORMAL':
            required[name].add('Denoising Normal')
    if mode == 'compositor':
        for link in scene.node_tree.links:
            if link.from_node.type != 'R_LAYERS':
                continue
            name = link.from_node.layer or layers[0]
            if name not in required:
                raise ValueError('Compositor references an unavailable view layer: ' + name)
            required[name].add(link.from_socket.name)
    return {'schema': 1, 'mode': mode, 'layers': {
        name: sorted(passes) for name, passes in required.items()}}


def resolve_output_channels(channels, requirements):
    groups = {}
    for channel in channels:
        pieces = channel.rsplit('.', 2)
        if len(pieces) != 3:
            raise ValueError('Unrecognized EXR channel: ' + channel)
        layer, name, component = pieces
        groups.setdefault((layer, name), {})[component] = channel
    selected = set(groups) if requirements['mode'] == 'multilayer' else set()
    for layer, passes in requirements['layers'].items():
        for requested in passes:
            candidates = _PASS_ALIASES.get(requested, (requested,))
            name = next((candidate for candidate in candidates if (layer, candidate) in groups), None)
            if name is None:
                raise ValueError('Missing required output pass: ' + layer + '.' + requested)
            selected.add((layer, name))
    for layer, name in list(selected):
        if name in _LIGHT_PASSES:
            color = (layer, name[:-3] + 'Col')
            if color not in groups:
                raise ValueError('Missing required light-pass color: ' + '.'.join(color))
            selected.add(color)
    for layer, name in sorted(selected):
        components = groups[(layer, name)]
        expected = ('RGBA' if name == 'Combined' else 'XYZ' if name == 'Denoising Normal'
                    else 'RGB' if name in _COLOR_PASSES else '')
        missing = set(expected) - set(components)
        if missing:
            raise ValueError('Missing required EXR channels: ' + ', '.join(
                layer + '.' + name + '.' + component for component in sorted(missing)))
    keep = sorted(channel for key in selected for channel in groups[key].values())
    finite = sorted(channel for key in selected if key[1] not in _DATA_PASSES
                    for channel in groups[key].values())
    return {'keep': keep, 'finite': finite, 'discarded': sorted(set(channels) - set(keep)),
            'light_passes': sorted({name for _, name in selected} & _LIGHT_PASSES)}


def _pixel_validator(channels, source):
    import numpy as np
    row = 0
    required = set(channels)

    def validate(data, names):
        nonlocal row
        for index, name in enumerate(names):
            if name not in required:
                continue
            invalid = ~np.isfinite(data[:, index, :])
            if invalid.any():
                y, x = np.argwhere(invalid)[0]
                value = data[int(y), index, int(x)]
                raise NonFinitePassError(
                    f'Required output pass {name} contains {value} at x={int(x)}, '
                    f'y={row + int(y)} in {Path(source).name}. '
                    'This result cannot be used; its invalid values were not replaced or hidden.')
        row += data.shape[0]
    return validate


def validate_output_pixels(path, requirements, metadata=None):
    import exr_zip
    metadata = inspect(path) if metadata is None else metadata
    resolved = resolve_output_channels(metadata['channels'], requirements)
    exr_zip.scan(path, _pixel_validator(resolved['finite'], path))
    return {'scope': requirements['mode'], 'checked_channels': resolved['finite'],
            'ignored_channels': resolved['discarded']}


def auxiliary_color_passes(scene):
    result = {}
    for layer in scene.view_layers:
        if not layer.use:
            continue
        extra = []
        for attribute, prefix in _LIGHT_FAMILIES:
            if (getattr(layer, 'use_pass_' + attribute + '_direct') or getattr(layer, 'use_pass_' + attribute + '_indirect')) and not getattr(layer, 'use_pass_' + attribute + '_color'):
                extra.append(prefix + 'Col')
        if extra:
            result[layer.name] = extra
    return result


def prepare_sample_passes(scene):
    extra = auxiliary_color_passes(scene)
    for layer in scene.view_layers:
        if layer.name not in extra:
            continue
        for attribute, prefix in _LIGHT_FAMILIES:
            if prefix + 'Col' in extra[layer.name]:
                setattr(layer, 'use_pass_' + attribute + '_color', True)
    return extra


def merge_images(inputs, output, scene):
    """Merge only output dependencies, retaining source EXRs unchanged."""
    import _cycles
    import exr_zip
    sources = [Path(path) for path in inputs]
    if not sources:
        raise ValueError('No sample images to merge')
    output = Path(output)
    if output.resolve() in {path.resolve() for path in sources}:
        raise ValueError('Merge output must not overwrite a source sample image')
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = inspect(sources[0])
    requirements = output_requirements(scene)
    resolved = resolve_output_channels(metadata['channels'], requirements)
    input_metadata = [metadata]
    for source in sources[1:]:
        other = inspect(source)
        if any(other[key] != metadata[key] for key in ('dimensions', 'channels')):
            raise ValueError('Sample files have different dimensions or render passes')
        input_metadata.append(other)
    removed = [layer + '.' + name + '.' + component for layer, names in auxiliary_color_passes(scene).items() for name in names for component in 'RGB']
    removed = sorted(set(removed) & set(resolved['keep']))
    corrected = resolved['light_passes']

    def checked_transform(path, direction=None):
        validate = _pixel_validator(resolved['finite'], path)
        light = exr_zip.light_transform(direction) if direction and corrected else None

        def apply(data, names):
            validate(data, names)
            if light is not None:
                light(data, names)
        return apply

    with tempfile.TemporaryDirectory(prefix='node-render-merge-', dir=output.parent) as directory:
        directory = Path(directory)
        final = directory / 'validated.exr'
        if len(sources) == 1:
            exr_zip.transform(sources[0], final, checked_transform(sources[0]),
                              drop_channels=removed, keep_channels=resolved['keep'])
        else:
            linearized = []
            for index, path in enumerate(sources):
                target = directory / ('input_%04d.exr' % index)
                exr_zip.transform(path, target, checked_transform(path, 'multiply'),
                                  keep_channels=resolved['keep'])
                linearized.append(str(target))
            merged = directory / 'additive.exr'
            _cycles.merge(input=linearized, output=str(merged))
            exr_zip.transform(merged, final, checked_transform(merged, 'divide'), drop_channels=removed)
        expected = {layer: sum(item['samples'][layer] for item in input_metadata)
                    for layer in metadata['samples']}
        merged_metadata = inspect(final, dimensions=metadata['dimensions'])
        if merged_metadata['samples'] != expected:
            raise ValueError('Merged EXR sample weights differ from the input sample counts')
        final_channels = [name for name in resolved['finite'] if name not in removed]
        final.replace(output)
    return {'method': 'color-reconstructed-light-passes' if corrected else 'native-weighted',
            'output_scope': requirements['mode'], 'corrected_passes': corrected,
            'removed_auxiliary_channels': removed,
            'ignored_output_channels': resolved['discarded'],
            'validated_output_channels': final_channels}
