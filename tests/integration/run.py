import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import shutil
import tempfile
import time
import uuid

import numpy as np
import OpenEXR
from PIL import Image


NODES = [{'id': 'test-node-a', 'name': 'Logical A'}, {'id': 'test-node-b', 'name': 'Logical B'}]
HERE = Path(__file__).resolve().parent


def execute(blender, blend, payload, directory):
    if payload.get('start_delay'):
        time.sleep(payload['start_delay'])
    path = directory / (payload['task_id'] + '.json')
    log = path.with_suffix('.log')
    path.write_text(json.dumps(payload), encoding='utf-8')
    with log.open('w', encoding='utf-8') as output:
        result = subprocess.run([str(blender), '-b', '--factory-startup', '--disable-autoexec', str(blend), '-t', '4', '--python-exit-code', '1',
                                 '--python', str(HERE / 'blender_driver.py'), '--', str(path)],
                                stdout=output, stderr=subprocess.STDOUT, timeout=240)
    if result.returncode:
        raise RuntimeError(f'{payload["task_id"]} failed; see {log}')


def compare_pixels(reference, actual):
    with Image.open(reference) as a, Image.open(actual) as b:
        left, right = np.asarray(a).astype(float), np.asarray(b).astype(float)
    assert left.shape == right.shape
    delta = np.abs(left - right)
    result = {'png_max_code_difference': float(delta.max()), 'png_rms_code_difference': float(np.sqrt((delta ** 2).mean()))}
    assert result['png_max_code_difference'] <= 2, result
    return result


def compare_linear(reference, actual, ignored_channels=()):
    with OpenEXR.File(str(reference), separate_channels=True) as a, OpenEXR.File(str(actual), separate_channels=True) as b:
        ac, bc = a.channels(), b.channels()
        assert set(ac) - set(ignored_channels) == set(bc), (set(ac) - set(bc), set(bc) - set(ac))
        maximum = 0.0
        combined_maximum = 0.0
        channel_count = len(bc)
        for name in bc:
            left, right = ac[name].pixels, bc[name].pixels
            assert np.isfinite(right).all(), name
            light_pass = name.rsplit('.', 2)[-2] in {'DiffDir', 'DiffInd', 'GlossDir', 'GlossInd', 'TransDir', 'TransInd'}
            assert np.allclose(left, right, rtol=2e-5 if light_pass else 5e-6, atol=5e-6), name
            maximum = max(maximum, float(np.abs(left.astype(float)-right.astype(float)).max()))
            if '.Combined.' in name:
                combined_maximum = max(combined_maximum, float(np.abs(left.astype(float)-right.astype(float)).max()))
    return {'linear_max_abs_difference': maximum, 'combined_max_abs_difference': combined_maximum, 'linear_channels': channel_count}


def compare_encoding(reference, actual):
    with OpenEXR.File(str(reference), separate_channels=True) as left, OpenEXR.File(str(actual), separate_channels=True) as right:
        assert left.header()['compression'] == right.header()['compression']
        left_types = {key: str(value.pixels.dtype) for key, value in left.channels().items()}
        right_types = {key: str(value.pixels.dtype) for key, value in right.channels().items()}
        assert left_types == right_types
        return {'compression': str(right.header()['compression']), 'channel_types': sorted(set(right_types.values()))}


def run_case(args, name, *, samples=24, parallel=True, history_root=None, camera_cut=False, phase='samples', frame=1, profile_revision=None, delayed_second=0):
    job_id = str(uuid.uuid4())
    directory = args.work_dir / ('job_' + name + '_' + job_id[:8])
    directory.mkdir()
    output = directory / 'output'
    learning_case = name in ('cold', 'warm', 'warm_delayed', 'cut', 'profile_change')
    fixture_name = 'diffuse' if learning_case else 'motion_blur' if name == 'native_animation' else name
    blend = args.work_dir / 'fixtures' / (fixture_name + '.blend')
    fixture = blend.stem
    config = {'job_id': job_id, 'scene': 'Node Render ' + fixture, 'samples': samples,
              'nodes': NODES, 'manager_url': 'http://127.0.0.1:8080', 'project_key': fixture,
              'learning_mode': 'AUTO', 'mode': 'STILL' if phase == 'samples' else 'ANIMATION', 'frame': frame,
              'version': '0.4.5', 'readiness_timeout': 90 if parallel else .2}
    common = {'config': config, 'runtime': str(args.runtime), 'output': str(output),
              'history_root': str(history_root or directory / 'shared'), 'camera_cut': camera_cut,
              'profile_revision': profile_revision, 'resolution': [384, 256] if learning_case else None}
    tasks = []
    if phase == 'samples':
        tasks = [dict(common, phase='samples', task_id=f'slot-{i}', identity=node, start_delay=delayed_second if i == 1 else 0) for i, node in enumerate(NODES)]
    else:
        tasks = [dict(common, phase='frame', task_id='native-frame', identity=NODES[0])]
    if parallel:
        with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
            futures = [executor.submit(execute, args.blender, blend, task, directory) for task in tasks]
            for future in futures:
                future.result()
    else:
        for task in tasks:
            execute(args.blender, blend, task, directory)
    if phase == 'samples':
        execute(args.blender, blend, dict(common, phase='merge', task_id='merge', identity=NODES[0]), directory)
    execute(args.blender, blend, dict(common, phase='reference', task_id='reference', identity=NODES[0]), directory)
    performance = json.loads((output / f'frame_{frame:06d}' / 'performance.json').read_text())
    result = {'case': name, 'mode': performance['mode'], 'samples': samples, 'frame': frame,
              'source': performance.get('plan', {}).get('source'), 'output_directory': directory.name}
    if name == 'stereo':
        actual_files = {Path(item['output']).name: item for item in performance['outputs']}
        assert set(actual_files) == {f'frame_{frame:06d}_L.png', f'frame_{frame:06d}_R.png'}
        result['views'] = {}
        for suffix in ('L', 'R'):
            result['views'][suffix] = compare_pixels(output / f'reference_final_{suffix}.png', output / actual_files[f'frame_{frame:06d}_{suffix}.png']['output'])
    else:
        actual = output / performance['output']
        if actual.suffix == '.exr':
            result['final_exr'] = compare_linear(output / 'reference_final.exr', actual)
            result['final_exr_encoding'] = compare_encoding(output / 'reference_final.exr', actual)
        else:
            result.update(compare_pixels(output / 'reference_final.png', actual))
    if performance['mode'] == 'samples':
        assert performance['contributed_samples'] == samples
        ignored = (performance.get('merge_method') or {}).get('ignored_output_channels', [])
        result.update(compare_linear(output / 'reference_raw.exr', output / f'frame_{frame:06d}' / 'merged-linear.exr', ignored))
        parts = [part for node in performance['nodes'] for part in node['parts']]
        assert all(part['seconds'] > 0 and part['save_seconds'] >= 0 for part in parts)
        result['parts'] = len(parts)
        result['calibration'] = performance['plan'].get('calibration')
        result['phases'] = {phase: sum(part['phase'] == phase for part in parts) for phase in ('pilot', 'production')}
        result['merge'] = performance.get('merge_method')
        if result['calibration']:
            assert result['phases']['pilot'] == len(performance['plan']['calibration_slots'])
            assert result['phases']['production'] <= len(NODES)
            assert sum(p['length'] for p in parts) == samples
        if delayed_second:
            assert result['source'] == 'history' and result['calibration'] is None
            assert result['phases'] == {'pilot': 0, 'production': 2}
            result['second_node_start_delay_seconds'] = delayed_second
    print(json.dumps(result), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--blender', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, default=HERE.parents[1] / 'addon/node_render/runtime')
    parser.add_argument('--work-dir', type=Path, default=Path(tempfile.mkdtemp(prefix='node-render-integration-')))
    parser.add_argument('--cases', nargs='*', default=['diffuse', 'glass', 'metallic', 'volume', 'transparent', 'dof', 'motion_blur', 'multiple_layers', 'custom_aov', 'unsafe_pass', 'unsafe_adaptive', 'stereo', 'compositor_only', 'light_passes', 'light_passes_exr', 'light_passes_layers', 'light_passes_denoise', 'light_passes_zero', 'light_passes_black', 'layer_dot', 'multilayer_compositor', 'denoised_multilayer', 'panoramic', 'orthographic', 'packed_texture', 'light_groups', 'multilayer_half', 'learning', 'animation'])
    args = parser.parse_args()
    args.work_dir = args.work_dir.resolve()
    args.runtime = args.runtime.resolve()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    with (args.work_dir / 'fixtures.log').open('w') as output:
        subprocess.run([str(args.blender), '-b', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1', '--python', str(HERE / 'fixtures.py'), '--', '--output', str(args.work_dir / 'fixtures')], stdout=output, stderr=subprocess.STDOUT, check=True, timeout=120)
    results = []
    for name in args.cases:
        if name == 'learning':
            history = args.work_dir / 'learning_history'
            cold = run_case(args, 'cold', samples=128, parallel=True, history_root=history)
            branches = {}
            for label in ('warm', 'delayed', 'hardware', 'cut'):
                branches[label] = args.work_dir / ('history_branch_' + label)
                shutil.copytree(history, branches[label])
            delayed = run_case(args, 'warm_delayed', samples=128, parallel=True, history_root=branches['delayed'], delayed_second=13)
            warm = run_case(args, 'warm', samples=128, parallel=True, history_root=branches['warm'])
            changed = run_case(args, 'profile_change', samples=128, parallel=True, history_root=branches['hardware'], profile_revision='simulated-hardware-change')
            cut = run_case(args, 'cut', samples=128, parallel=True, history_root=branches['cut'], camera_cut=True)
            assert cold['calibration'] and warm['calibration'] is None and changed['calibration'] and cut['calibration']
            assert warm['source'] == 'history'
            results.extend((cold, warm, delayed, changed, cut))
        elif name == 'animation':
            results.append(run_case(args, 'native_animation', phase='frame', frame=2))
        else:
            results.append(run_case(args, name, frame=2 if name == 'motion_blur' else 1))
        (args.work_dir / 'results.json').write_text(json.dumps(results, indent=2))
    print('INTEGRATION_PASSED', len(results), args.work_dir)


if __name__ == '__main__':
    main()
