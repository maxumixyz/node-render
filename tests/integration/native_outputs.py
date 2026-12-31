"""Exercise real Blender native output paths against native reference renders."""

import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import uuid
import zlib


CASES = ('png', 'png16', 'jpeg', 'exr_half_piz', 'multilayer_half_piz',
         'stereo', 'cropped_border', 'compositor_file_output', 'two_frame_sequence',
         'stereo_save_retry', 'cropped_border_save_retry', 'stereo_multiview_exr', 'viewer_only')
HERE = Path(__file__).resolve().parent


def checksum(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def settings(scene):
    render, image = scene.render, scene.render.image_settings
    result = {name: getattr(image, name) for name in ('file_format', 'color_mode', 'color_depth', 'exr_codec', 'quality', 'compression', 'views_format')}
    result.update({name: getattr(render, name) for name in ('use_border', 'use_crop_to_border', 'border_min_x', 'border_max_x', 'border_min_y', 'border_max_y', 'use_multiview', 'use_compositing')})
    result.update({name: getattr(scene.cycles, name) for name in ('samples', 'seed', 'use_adaptive_sampling', 'use_denoising')})
    return result


def child(payload):
    import bpy
    sys.path.insert(0, payload['runtime'])
    sys.path.insert(0, str(HERE))
    from fixtures import make_scene
    import worker

    case = payload['case']
    directory = Path(payload['directory'])
    directory.mkdir(parents=True, exist_ok=True)
    root = directory / 'shared result with spaces'
    root.mkdir()
    worker.HERE = directory / 'shared metadata' / 'addon' / 'runtime'
    scene = make_scene('diffuse')
    scene.name = 'Native Output Fixture'
    scene.render.resolution_x, scene.render.resolution_y = 48, 32
    scene.render.threads = 2
    scene.cycles.samples = 8
    scene.render.use_compositing = False
    image = scene.render.image_settings
    if case == 'png16':
        image.color_depth = '16'
    elif case == 'jpeg':
        image.file_format, image.color_mode, image.quality = 'JPEG', 'RGB', 91
    elif case in {'exr_half_piz', 'multilayer_half_piz'}:
        image.file_format = 'OPEN_EXR' if case == 'exr_half_piz' else 'OPEN_EXR_MULTILAYER'
        image.color_depth, image.exr_codec = '16', 'PIZ'
    elif case in {'stereo', 'stereo_save_retry', 'stereo_multiview_exr'}:
        scene.render.use_multiview = True
        scene.render.views_format = 'STEREO_3D'
        image.views_format = 'INDIVIDUAL'
        if case == 'stereo_multiview_exr':
            image.file_format, image.color_depth, image.exr_codec = 'OPEN_EXR_MULTILAYER', '32', 'ZIP'
            image.views_format = 'MULTIVIEW'
    elif case in {'cropped_border', 'cropped_border_save_retry'}:
        scene.render.use_border = scene.render.use_crop_to_border = True
        scene.render.border_min_x = scene.render.border_min_y = .25
        scene.render.border_max_x = scene.render.border_max_y = .75
    elif case == 'compositor_file_output':
        scene.render.use_compositing = True
        tree = scene.node_tree
        output = tree.nodes.new('CompositorNodeOutputFile')
        output.name = 'Preserved File Output'
        output.base_path = str(directory / 'side outputs')
        output.format.file_format = 'PNG'
        output.file_slots[0].path = 'color_####'
        source = next(node for node in tree.nodes if node.type == 'R_LAYERS')
        tree.links.new(source.outputs['Image'], output.inputs[0])
    elif case == 'viewer_only':
        scene.render.use_compositing = True
        tree = scene.node_tree
        for node in list(tree.nodes):
            if node.type == 'COMPOSITE':
                tree.nodes.remove(node)
        source = next(node for node in tree.nodes if node.type == 'R_LAYERS')
        viewer = tree.nodes.new('CompositorNodeViewer')
        tree.links.new(source.outputs['Image'], viewer.inputs['Image'])
    elif case == 'two_frame_sequence':
        sphere = bpy.data.objects['Sphere']
        sphere.location.x = -.4
        sphere.keyframe_insert(data_path='location', frame=1)
        sphere.location.x = .7
        sphere.keyframe_insert(data_path='location', frame=2)
    scene.frame_set(1)
    expected_settings = settings(scene)
    blend = directory / '场景 snapshot with spaces.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    frames = [1, 2] if case == 'two_frame_sequence' else [1]
    references = {}
    for frame in frames:
        scene.frame_set(frame)
        reference = directory / ('reference_%06d' % frame)
        reference.mkdir()
        scene.render.filepath = str(reference / ('final' + scene.render.file_extension))
        if case == 'compositor_file_output':
            scene.node_tree.nodes['Preserved File Output'].base_path = str(directory / 'reference side outputs')
        assert 'FINISHED' in bpy.ops.render.render(write_still=True)
        references[frame] = {path.name[len('final'):]: str(path) for path in reference.glob('final*') if path.is_file()}
        assert references[frame]
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    scene = bpy.context.scene
    identity = {'id': 'native-test-node', 'name': 'Native Test Computer'}
    cfg = {'version': worker.VERSION, 'job_id': str(uuid.uuid4()), 'project_key': 'native-' + case,
           'scene': scene.name, 'samples': scene.cycles.samples, 'nodes': [identity],
           'manager_url': 'http://127.0.0.1:8080', 'learning_mode': 'AUTO',
           'mode': 'ANIMATION' if len(frames) > 1 else 'STILL', 'frame': 1,
           'frame_count': len(frames)}
    if len(frames) > 1:
        cfg['frame_plan'] = {'frames': frames}
    phase = 'sequence' if len(frames) > 1 else 'frame'
    eligibility = worker.inspect_scene(scene)
    if case == 'viewer_only':
        assert not eligibility['supported'] and 'compositor_output' in eligibility['codes']
    render_events = []
    def record_render(*unused):
        render_events.append(True)
    bpy.app.handlers.render_post.append(record_render)
    injected = []
    original_validator = worker.image_io.validate_image
    if case.endswith('_save_retry'):
        def fail_once(path):
            if not injected:
                injected.append(str(path))
                raise ValueError('Injected incomplete first native save')
            return original_validator(path)
        worker.image_io.validate_image = fail_once
    try:
        worker.run(cfg, phase, 'native-render', identity=identity, job_root=str(root))
    finally:
        worker.image_io.validate_image = original_validator
        if record_render in bpy.app.handlers.render_post:
            bpy.app.handlers.render_post.remove(record_render)
    assert len(render_events) == (2 if case == 'stereo_save_retry' else len(frames)), (case, render_events)
    if case.endswith('_save_retry'):
        assert len(injected) == 1
    if phase == 'sequence':
        worker.run(cfg, 'sequence-finish', 'native-finish', identity=identity, job_root=str(root))
    assert settings(scene) == expected_settings, (expected_settings, settings(scene))
    pairs = []
    for frame in frames:
        report = json.loads((root / ('frame_%06d' % frame) / 'performance.json').read_text())
        assert report['status'] == 'completed'
        actual = {Path(item['output']).name[len('frame_%06d' % frame):]: item for item in report['outputs']}
        assert set(actual) == set(references[frame]), (actual, references[frame])
        for suffix, item in actual.items():
            path = root / item['output']
            assert checksum(path) == item['sha256']
            pairs.append({'reference': references[frame][suffix], 'actual': str(path), 'suffix': suffix, 'frame': frame})
    if case in {'stereo', 'stereo_save_retry'}:
        assert len(pairs) == 2, pairs
    side_pairs = []
    if case == 'compositor_file_output':
        assert scene.node_tree.nodes['Preserved File Output'].base_path == str(directory / 'side outputs')
        for reference in (directory / 'reference side outputs').glob('*'):
            actual = directory / 'side outputs' / reference.name
            assert actual.is_file(), actual
            side_pairs.append({'reference': str(reference), 'actual': str(actual)})
        assert side_pairs
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    original = worker._whole_frame
    def unexpected_render(*args, **kwargs):
        raise AssertionError('A completed native output unexpectedly rendered again')
    worker._whole_frame = unexpected_render
    try:
        worker.run(cfg, phase, 'native-render', identity=identity, job_root=str(root))
        if phase == 'sequence':
            worker.run(cfg, 'sequence-finish', 'native-finish', identity=identity, job_root=str(root))
    finally:
        worker._whole_frame = original
    result = {'case': case, 'version': worker.VERSION, 'blender': bpy.app.version_string,
              'build': bpy.app.build_hash.decode(), 'settings': expected_settings,
              'eligibility': eligibility, 'pairs': pairs, 'side_pairs': side_pairs,
              'completed_retry_without_render': True, 'native_render_calls': len(render_events)}
    (directory / 'child_result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


def png_payload(path):
    data = Path(path).read_bytes()
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    cursor, compressed, header = 8, bytearray(), None
    while cursor < len(data):
        size = struct.unpack_from('>I', data, cursor)[0]
        kind = data[cursor + 4:cursor + 8]
        value = data[cursor + 8:cursor + 8 + size]
        if kind == b'IHDR':
            header = struct.unpack('>IIBBBBB', value)
        elif kind == b'IDAT':
            compressed.extend(value)
        cursor += size + 12
        if kind == b'IEND':
            break
    assert header and compressed
    return header, zlib.decompress(compressed)


def compare_pair(pair):
    import numpy as np
    from PIL import Image
    reference, actual = Path(pair['reference']), Path(pair['actual'])
    if actual.suffix.lower() == '.png':
        left, right = png_payload(reference), png_payload(actual)
        assert left == right, (reference, actual, 'PNG pixel payload differs')
        return {'format': 'PNG', 'width': right[0][0], 'height': right[0][1], 'bit_depth': right[0][2], 'pixels_exact': True}
    if actual.suffix.lower() in {'.jpg', '.jpeg'}:
        with Image.open(reference) as left, Image.open(actual) as right:
            a, b = np.asarray(left), np.asarray(right)
            np.testing.assert_array_equal(a, b)
            return {'format': right.format, 'width': right.width, 'height': right.height, 'pixels_exact': True}
    if actual.suffix.lower() == '.exr':
        import OpenEXR
        with OpenEXR.File(str(reference), separate_channels=True) as left, OpenEXR.File(str(actual), separate_channels=True) as right:
            a, b = left.channels(), right.channels()
            assert set(a) == set(b)
            assert left.header()['compression'] == right.header()['compression']
            for name in a:
                assert a[name].pixels.dtype == b[name].pixels.dtype
                np.testing.assert_array_equal(a[name].pixels, b[name].pixels)
            return {'format': 'EXR', 'compression': str(right.header()['compression']),
                    'channel_types': sorted({str(value.pixels.dtype) for value in b.values()}),
                    'channels': len(b), 'pixels_exact': True}
    raise AssertionError('Unexpected fixture output: ' + str(actual))


def main():
    if '--child' in sys.argv:
        child(json.loads(Path(sys.argv[sys.argv.index('--child') + 1]).read_text(encoding='utf-8')))
        return
    parser = argparse.ArgumentParser()
    parser.add_argument('--blender', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, default=HERE.parents[1] / 'addon/node_render/runtime')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cases', default=','.join(CASES))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    selected = args.cases.split(',')
    if set(selected) - set(CASES):
        raise ValueError('Unknown native output case')
    results = []
    for case in selected:
        directory = (args.output / (case + '-' + uuid.uuid4().hex[:8])).resolve()
        directory.mkdir()
        payload = {'case': case, 'runtime': str(args.runtime.resolve()), 'directory': str(directory)}
        payload_path = directory / 'payload.json'
        payload_path.write_text(json.dumps(payload), encoding='utf-8')
        started = time.monotonic()
        with (directory / 'blender.log').open('w', encoding='utf-8') as log:
            process = subprocess.run([str(args.blender.resolve()), '-b', '--factory-startup', '--disable-autoexec',
                                      '-t', '2', '--python-exit-code', '1', '--python', str(Path(__file__).resolve()),
                                      '--', '--child', str(payload_path)], stdout=log, stderr=subprocess.STDOUT, timeout=240)
        if process.returncode:
            raise RuntimeError(f'Native {case} failed; see {directory / "blender.log"}')
        result = json.loads((directory / 'child_result.json').read_text(encoding='utf-8'))
        result['comparisons'] = [compare_pair(pair) for pair in result['pairs']]
        result['side_comparisons'] = [compare_pair(pair) for pair in result['side_pairs']]
        result['seconds'] = time.monotonic() - started
        if case == 'png16':
            assert result['comparisons'][0]['bit_depth'] == 16
        if case in {'cropped_border', 'cropped_border_save_retry'}:
            assert (result['comparisons'][0]['width'], result['comparisons'][0]['height']) == (24, 16)
        if 'piz' in case:
            assert 'PIZ' in result['comparisons'][0]['compression']
            assert 'float16' in result['comparisons'][0]['channel_types']
        result['status'] = 'passed'
        results.append(result)
        (args.output / 'results.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
        print(json.dumps({'case': case, 'status': 'passed', 'outputs': len(result['pairs']), 'seconds': round(result['seconds'], 2)}), flush=True)
    print(json.dumps({'status': 'passed', 'cases': len(results), 'results': str(args.output / 'results.json')}), flush=True)


if __name__ == '__main__':
    main()
