"""Exercise output-aware merging with real Cycles files and injected pass faults."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback


HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[1] / 'addon/node_render/runtime'
LIGHT_PASSES = ('DiffDir', 'DiffInd', 'GlossDir', 'GlossInd')
SAMPLES = 32


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def blender_main(output, runtime, selected_cases=None):
    import bpy
    import numpy as np
    import _cycles

    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(runtime))
    from fixtures import make_scene
    import exr
    import exr_zip
    import postprocess

    scene = make_scene('light_passes')
    scene.cycles.samples = SAMPLES
    scene.cycles.use_denoising = False
    scene.use_nodes = False
    scene.render.use_compositing = False
    scene.render.image_settings.file_format = 'PNG'
    for layer in scene.view_layers:
        layer.use_pass_mist = True
        layer.use_pass_object_index = True
        for family in ('diffuse', 'glossy', 'transmission'):
            for kind in ('direct', 'indirect', 'color'):
                setattr(layer, 'use_pass_' + family + '_' + kind, True)
    fixture = output / 'fixture.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(fixture))
    scene.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.exr_codec = 'ZIP'
    for label, offset, length in (('full', 0, 32), ('a', 0, 7), ('b', 7, 25)):
        scene.cycles.use_sample_subset = label != 'full'
        scene.cycles.sample_offset = offset
        scene.cycles.sample_subset_length = length
        scene.render.filepath = str(output / (label + '.exr'))
        bpy.ops.render.render(write_still=True)
        exr.inspect(output / (label + '.exr'), expected=length, total=SAMPLES, patch=True)

    def inject(source, target, passes, component=None, value=float('nan')):
        block_y = 0
        counts = {}

        def change(data, names):
            nonlocal block_y
            for index, name in enumerate(names):
                pieces = name.rsplit('.', 2)
                if len(pieces) != 3 or pieces[1] not in passes or (component and pieces[2] != component):
                    continue
                for row, column in ((1, 7), (8, 23), (17, 34), (24, 43), (33, 12), (40, 51), (55, 65)):
                    if block_y <= row < block_y + data.shape[0]:
                        data[row - block_y, index, column] = value
                        counts[name] = counts.get(name, 0) + 1
            block_y += data.shape[0]

        exr_zip.transform(source, target, change)
        assert counts and all(value == 7 for value in counts.values()), counts
        return counts

    bad_light = output / 'b-bad-light.exr'
    injected = inject(output / 'b.exr', bad_light, LIGHT_PASSES)
    assert len(injected) == 12
    bad_beauty = output / 'b-bad-beauty.exr'
    inject(output / 'b.exr', bad_beauty, {'Combined'}, component='R')
    bad_albedo = output / 'b-bad-albedo.exr'
    inject(output / 'b.exr', bad_albedo, {'Denoising Albedo'}, component='R')
    bad_infinite = output / 'b-infinite-light.exr'
    inject(output / 'b.exr', bad_infinite, {'DiffDir'}, component='R', value=float('inf'))
    missing_beauty = output / 'b-missing-beauty-channel.exr'
    exr_zip.transform(output / 'b.exr', missing_beauty, drop_channels=['Main.Combined.R'])
    missing_albedo = output / 'b-missing-albedo-channel.exr'
    exr_zip.transform(output / 'b.exr', missing_albedo, drop_channels=['Main.Denoising Albedo.G'])
    infinite_depth = output / 'b-infinite-depth.exr'
    inject(output / 'b.exr', infinite_depth, {'Depth'}, component='Z', value=float('inf'))
    sources = [output / 'a.exr', output / 'b.exr', bad_light, bad_beauty, bad_albedo, bad_infinite,
               missing_beauty, missing_albedo, infinite_depth]
    original_hashes = {path.name: sha256(path) for path in sources}
    reference = output / 'native-weighted-reference.exr'
    _cycles.merge(input=[str(output / 'a.exr'), str(output / 'b.exr')], output=str(reference))

    probe_number = 0

    def flat_pixels(path):
        image = bpy.data.images.load(str(path), check_existing=False)
        try:
            assert image.size[:] == (80, 64), (path.name, image.size[:])
            array = np.empty(80 * 64 * 4, dtype=np.float32)
            assert len(image.pixels) == len(array), (path.name, len(image.pixels))
            image.pixels.foreach_get(array)
            return array.reshape(64, 80, 4)
        finally:
            bpy.data.images.remove(image)

    def pixels(path, pass_name='Combined'):
        nonlocal probe_number
        if path.suffix != '.exr':
            return flat_pixels(path)
        probe_number += 1
        target = output / ('probe_%03d.exr' % probe_number)
        probe = bpy.context.scene.copy()
        image = bpy.data.images.load(str(path), check_existing=False)
        try:
            probe.use_nodes = True
            probe.render.use_compositing = True
            probe.render.use_sequencer = False
            probe.render.use_stamp = False
            probe.render.filepath = str(target)
            probe.render.image_settings.file_format = 'OPEN_EXR'
            probe.render.image_settings.color_depth = '32'
            probe.render.image_settings.color_mode = 'RGBA'
            probe.render.image_settings.exr_codec = 'ZIP'
            tree = probe.node_tree
            tree.nodes.clear()
            node = tree.nodes.new('CompositorNodeImage')
            node.image = image
            node.layer = 'Main'
            node.update()
            sink = tree.nodes.new('CompositorNodeComposite')
            assert node.outputs.get(pass_name) is not None, (path.name, pass_name, node.outputs.keys())
            tree.links.new(node.outputs[pass_name], sink.inputs['Image'])
            bpy.ops.render.render(write_still=True, scene=probe.name)
        finally:
            bpy.data.scenes.remove(probe)
            bpy.data.images.remove(image)
        result = flat_pixels(target)
        target.unlink()
        return result

    def reset(denoise=False, compositor=False, required_light=False, multilayer=False, disabled_compositor=False):
        bpy.ops.wm.open_mainfile(filepath=str(fixture))
        current = bpy.context.scene
        current.cycles.use_denoising = denoise
        current.cycles.denoising_input_passes = 'RGB_ALBEDO_NORMAL'
        current.use_nodes = compositor or disabled_compositor
        current.render.use_compositing = compositor
        if compositor or disabled_compositor:
            tree = current.node_tree
            tree.nodes.clear()
            source = tree.nodes.new('CompositorNodeRLayers')
            sink = tree.nodes.new('CompositorNodeComposite')
            tree.links.new(source.outputs['DiffDir' if required_light or disabled_compositor else 'Image'], sink.inputs['Image'])
        if multilayer:
            current.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
            current.render.image_settings.color_depth = '32'
            current.render.image_settings.exr_codec = 'ZIP'
        return current

    cases = []

    def record(name, operation):
        if selected_cases and name not in selected_cases:
            return
        try:
            detail = operation() or {}
            cases.append(dict(name=name, status='passed', **detail))
            print('MERGE_OUTPUT_CASE_PASSED', name, flush=True)
        except Exception as error:
            cases.append({'name': name, 'status': 'failed', 'error': str(error), 'traceback': traceback.format_exc()})
            print('MERGE_OUTPUT_CASE_FAILED', name, repr(error), flush=True)
        report = {'blender_version': bpy.app.version_string, 'blender_build_hash': bpy.app.build_hash.decode(),
                  'device': 'CPU', 'input_channels': len(exr.inspect(output / 'a.exr')['channels']),
                  'injected_nonfinite_values': injected,
                  'source_hashes': original_hashes, 'cases': cases}
        (output / 'results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def compare(name, paths, reference_path, *, denoise=False, compositor=False, disabled_compositor=False):
        current = reset(denoise=denoise, compositor=compositor, disabled_compositor=disabled_compositor)
        merged = output / (name + '.exr')
        info = exr.merge_images(paths, merged, current)
        actual = pixels(merged)
        expected = pixels(reference_path)
        assert np.isfinite(actual).all()
        assert np.allclose(actual, expected, rtol=5e-6, atol=5e-6), float(np.abs(actual - expected).max())
        metadata = exr.inspect(merged)
        expected_samples = sum(exr.inspect(path)['samples']['Main'] for path in paths)
        assert metadata['samples'] == {'Main': expected_samples}, metadata['samples']
        assert not any(channel.rsplit('.', 2)[-2] in LIGHT_PASSES for channel in metadata['channels']), metadata['channels']
        settings = postprocess.denoise_settings(current)
        destination = postprocess.composite(current, merged, output / (name + '-final'), settings)
        png_actual = pixels(destination)
        current = reset(denoise=denoise, compositor=compositor, disabled_compositor=disabled_compositor)
        clean_destination = postprocess.composite(current, reference_path, output / (name + '-reference'), settings)
        png_expected = pixels(clean_destination)
        assert np.isfinite(png_actual).all()
        assert np.array_equal(png_actual, png_expected), float(np.abs(png_actual - png_expected).max())
        return {'method': info, 'channels': len(metadata['channels']), 'linear_max_abs': float(np.abs(actual - expected).max()),
                'png_max_abs': float(np.abs(png_actual - png_expected).max()), 'sample_count': expected_samples, 'source_unchanged': True}

    record('unused_nan_passes_plain_png', lambda: compare('plain', [output / 'a.exr', bad_light], reference))
    record('unused_nan_passes_disabled_compositor', lambda: compare('disabled-compositor', [output / 'a.exr', bad_light], reference, disabled_compositor=True))
    record('unused_nan_passes_beauty_compositor', lambda: compare('beauty-compositor', [output / 'a.exr', bad_light], reference, compositor=True))
    record('unused_nan_passes_single_input', lambda: compare('single', [bad_light], output / 'b.exr'))
    record('unused_infinite_light_pass_plain_png', lambda: compare('infinite', [output / 'a.exr', bad_infinite], reference))
    record('unused_nan_passes_denoised_png', lambda: compare('denoised', [output / 'a.exr', bad_light], reference, denoise=True))

    def rejects(name, paths, *, denoise=False, required_light=False, multilayer=False):
        current = reset(denoise=denoise, compositor=required_light, required_light=required_light, multilayer=multilayer)
        destination = output / (name + '.exr')
        try:
            exr.merge_images(paths, destination, current)
        except (ValueError, RuntimeError) as error:
            message = str(error)
            assert any(term in message.lower() for term in ('finite', 'nan', 'invalid')), message
            assert not destination.exists(), 'A rejected merge must not leave a final-looking file'
            return {'rejected_with': message}
        raise AssertionError('Non-finite data required by the output was accepted')

    record('required_combined_nan_rejected', lambda: rejects('bad-beauty', [output / 'a.exr', bad_beauty]))
    record('required_combined_nan_single_rejected', lambda: rejects('bad-beauty-single', [bad_beauty]))
    record('required_denoise_albedo_nan_rejected', lambda: rejects('bad-denoise', [output / 'a.exr', bad_albedo], denoise=True))
    record('required_compositor_light_nan_rejected', lambda: rejects('bad-compositor', [output / 'a.exr', bad_light], required_light=True))
    record('requested_multilayer_nan_rejected', lambda: rejects('bad-multilayer', [output / 'a.exr', bad_light], multilayer=True))
    record('requested_multilayer_nan_single_rejected', lambda: rejects('bad-multilayer-single', [bad_light], multilayer=True))

    def missing_required_channel(name, path, denoise=False):
        current = reset(denoise=denoise)
        destination = output / (name + '.exr')
        try:
            exr.merge_images([path], destination, current)
        except (ValueError, RuntimeError) as error:
            message = str(error)
            assert any(term in message.lower() for term in ('missing', 'incomplete', 'channel')), message
            assert not destination.exists()
            return {'rejected_with': message}
        raise AssertionError('Incomplete required pass was accepted')

    record('missing_combined_r_rejected', lambda: missing_required_channel('missing-beauty-result', missing_beauty))
    record('missing_denoise_albedo_g_rejected', lambda: missing_required_channel('missing-albedo-result', missing_albedo, denoise=True))

    def depth_sentinel_preserved():
        current = reset(multilayer=True)
        merged = output / 'allowed-infinite-depth.exr'
        info = exr.merge_images([infinite_depth], merged, current)
        actual, expected = pixels(merged, 'Depth'), pixels(infinite_depth, 'Depth')
        assert np.array_equal(actual, expected)
        assert np.isposinf(actual).sum() >= 7
        assert exr.inspect(merged)['channels'] == exr.inspect(infinite_depth)['channels']
        return {'method': info, 'positive_infinite_depth_components': int(np.isposinf(actual).sum()),
                'depth_values_preserved': True}

    record('multilayer_infinite_depth_sentinels_preserved', depth_sentinel_preserved)

    def early_validation():
        current = reset()
        requirements = exr.output_requirements(current)
        before = json.dumps(requirements, sort_keys=True)
        current.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
        current.render.image_settings.color_depth = '32'
        current.cycles.use_denoising = False
        exr.validate_output_pixels(bad_light, requirements, exr.inspect(bad_light))
        assert json.dumps(requirements, sort_keys=True) == before
        try:
            exr.validate_output_pixels(bad_beauty, requirements, exr.inspect(bad_beauty))
        except exr.NonFinitePassError as error:
            assert 'Combined' in str(error)
            return {'unused_fault_accepted': True, 'required_fault_rejected': str(error),
                    'original_output_contract_survives_temporary_exr_settings': True}
        raise AssertionError('Sample commit validation accepted invalid required beauty')

    record('early_validation_uses_original_output_contract', early_validation)

    def clean_multilayer():
        current = reset(multilayer=True)
        merged = output / 'clean-multilayer.exr'
        info = exr.merge_images([output / 'a.exr', output / 'b.exr'], merged, current)
        actual_channels = exr.inspect(merged)['channels']
        assert actual_channels == exr.inspect(output / 'full.exr')['channels']
        actual, expected = pixels(merged), pixels(output / 'full.exr')
        assert np.isfinite(actual).all()
        assert np.allclose(actual, expected, rtol=5e-6, atol=5e-6)
        light_errors = {}
        for pass_name in ('DiffDir', 'DiffInd', 'GlossDir', 'GlossInd', 'TransDir', 'TransInd'):
            light_actual = pixels(merged, pass_name)
            light_expected = pixels(output / 'full.exr', pass_name)
            assert np.isfinite(light_actual).all()
            assert np.allclose(light_actual, light_expected, rtol=2e-5, atol=5e-6), pass_name
            light_errors[pass_name] = float(np.abs(light_actual - light_expected).max())
        return {'channels': len(actual_channels), 'method': info, 'combined_max_abs': float(np.abs(actual - expected).max()),
                'native_reader_light_pass_max_abs': light_errors}

    record('clean_requested_multilayer_preserved', clean_multilayer)

    def worker_commit_guard(required_fault):
        import worker
        import state

        current = reset()
        label = 'required' if required_fault else 'unused'
        root = output / ('worker-' + label)
        identity = {'id': 'fault-fixture-worker', 'name': 'Fixture Worker'}
        task_id = 'worker-' + label
        config = {'job_id': 'test-' + label, 'frame': 1, 'samples': SAMPLES,
                  'project_key': 'output-contract-worker', 'nodes': [identity],
                  'learning_mode': 'AUTO', 'readiness_timeout': 0.1, 'mode': 'STILL',
                  'manager_url': 'http://127.0.0.1:8080', 'version': worker.VERSION}
        original_inspect, original_here = exr.inspect, worker.HERE
        injected_file = None
        worker.HERE = root / 'private-runtime' / 'runtime'

        def inspect_with_fault(path, *args, **kwargs):
            nonlocal injected_file
            path = Path(path)
            if injected_file is None and kwargs.get('patch') and path.suffix == '.exr':
                inject(path, path, {'Combined'} if required_fault else LIGHT_PASSES,
                       component='R' if required_fault else None)
                injected_file = path
            return original_inspect(path, *args, **kwargs)

        exr.inspect = inspect_with_fault
        error = None
        try:
            worker.render_samples(current, config, root, root / 'history', identity, task_id)
        except exr.NonFinitePassError as caught:
            error = caught
        finally:
            exr.inspect = original_inspect
            worker.HERE = original_here
        assert injected_file is not None
        value = state.read_json(root / 'frame_000001' / 'state.json')
        ticket = value['tickets'][task_id]
        if required_fault:
            assert error is not None
            assert 'Fixture Worker' in str(error) and 'Combined' in str(error)
            assert not ticket.get('complete')
            assert not ticket.get('checkpoints')
            assert not ticket.get('receipt')
            return {'rejected_with': str(error), 'invalid_checkpoint_written': False,
                    'invalid_receipt_written': False, 'actual_cycles_render': True}
        assert error is None
        assert ticket['complete'] is True
        receipt = ticket['receipt']
        assert receipt['output_requirements']['mode'] == 'beauty'
        assert receipt['parts']
        assert sum(part['length'] for part in receipt['parts']) == SAMPLES
        for part in receipt['parts']:
            checked = part['metadata']['output_validation']
            assert checked['scope'] == 'beauty', checked
            assert part['sha256'] == sha256(root / part['file'])
            assert ticket['checkpoints'][part['phase']] == part
        return {'committed_samples': SAMPLES, 'parts': len(receipt['parts']),
                'scope': receipt['output_requirements']['mode'],
                'checkpoint_validation_present': True, 'actual_cycles_render': True}

    record('worker_unused_fault_commits_valid_samples', lambda: worker_commit_guard(False))
    record('worker_required_fault_never_checkpoints', lambda: worker_commit_guard(True))

    def hashes_unchanged():
        final_hashes = {path.name: sha256(path) for path in sources}
        assert final_hashes == original_hashes
        return {'source_files': len(sources), 'sha256_match': True}

    record('all_original_sources_unchanged', hashes_unchanged)
    failures = [case for case in cases if case['status'] != 'passed']
    if failures:
        raise AssertionError(str(len(failures)) + ' merge output contract cases failed; see results.json')
    print('MERGE_OUTPUT_CONTRACT_PASSED', len(cases), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--blender', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, default=RUNTIME)
    parser.add_argument('--inside-blender', action='store_true')
    parser.add_argument('--cases', nargs='*')
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else None)
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.inside_blender:
        blender_main(args.output, args.runtime.resolve(), set(args.cases or ()))
        return
    if args.blender is None:
        parser.error('--blender is required')
    with (args.output / 'blender.log').open('w', encoding='utf-8') as stream:
        completed = subprocess.run([str(args.blender.resolve()), '-b', '-t', '4', '--factory-startup',
                                    '--disable-autoexec', '--python-exit-code', '1', '--python', str(Path(__file__).resolve()),
                                    '--', '--inside-blender', '--runtime', str(args.runtime.resolve()), '--output', str(args.output)] +
                                   (['--cases'] + args.cases if args.cases else []),
                                   stdout=stream, stderr=subprocess.STDOUT, timeout=300)
    if (args.output / 'results.json').exists():
        report = json.loads((args.output / 'results.json').read_text(encoding='utf-8'))
        print(json.dumps({'blender': report['blender_version'], 'build_hash': report['blender_build_hash'],
                          'cases': [{'name': item['name'], 'status': item['status'], **({'error': item['error']} if 'error' in item else {})}
                                    for item in report['cases']], 'report': str(args.output / 'results.json')},
                         ensure_ascii=False, indent=2))
    if completed.returncode:
        raise SystemExit('Blender integration failed; see ' + str(args.output / 'blender.log'))


if __name__ == '__main__':
    main()
