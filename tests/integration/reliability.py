import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import uuid

from run import HERE, NODES, compare_linear, compare_pixels, execute


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(args):
    directory = args.work_dir / ('reliability_' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True)
    blend = args.work_dir / 'fixtures' / 'diffuse.blend'
    assert blend.exists(), 'Run the integration matrix first to create its fixtures.'
    output = directory / 'output'
    cfg = {'job_id': str(uuid.uuid4()), 'scene': 'Node Render diffuse', 'samples': 24,
           'nodes': NODES, 'manager_url': 'http://127.0.0.1:8080', 'project_key': 'reliability',
           'learning_mode': 'AUTO', 'mode': 'STILL', 'frame': 1, 'version': '0.4.4', 'readiness_timeout': .2}
    common = {'config': cfg, 'runtime': str(args.runtime.resolve()), 'output': str(output),
              'history_root': str(directory / 'shared')}
    crashed = dict(common, phase='crash', task_id='slot-0', identity=NODES[0])
    try:
        execute(args.blender, blend, crashed, directory)
    except RuntimeError:
        pass
    else:
        raise AssertionError('Failure injection did not terminate the render')
    state_path = output / 'frame_000001' / 'state.json'
    state = json.loads(state_path.read_text())
    assert not state['tickets']['slot-0']['complete']
    retry = dict(common, phase='samples', task_id='slot-0', identity=NODES[1])
    execute(args.blender, blend, retry, directory)
    execute(args.blender, blend, dict(common, phase='samples', task_id='slot-1', identity=NODES[0]), directory)
    state = json.loads(state_path.read_text())
    assert state['tickets']['slot-0']['attempts'] == 2
    assert state['tickets']['slot-0']['receipt']['node_id'] == NODES[1]['id']
    first_receipt = state['tickets']['slot-0']['receipt']
    execute(args.blender, blend, retry, directory)
    state = json.loads(state_path.read_text())
    assert state['tickets']['slot-0']['receipt'] == first_receipt
    merge = dict(common, phase='merge', task_id='merge', identity=NODES[0])
    execute(args.blender, blend, merge, directory)
    final = output / 'frames/frame_000001.png'
    initial_hash = digest(final)
    expected = directory / 'expected.png'
    shutil.copyfile(final, expected)
    execute(args.blender, blend, merge, directory)
    assert digest(final) == initial_hash
    final.write_bytes(b'bad output injected by integration test')
    execute(args.blender, blend, merge, directory)
    compare_pixels(expected, final)
    execute(args.blender, blend, dict(common, phase='reference', task_id='reference', identity=NODES[0]), directory)
    result = {'failed_attempt_reassigned': True, 'committed_task_idempotent': True,
              'merge_idempotent': True, 'damaged_published_output_rebuilt': True}
    result.update(compare_pixels(output / 'reference_final.png', final))

    original = output / first_receipt['parts'][0]['file']
    original.write_bytes(original.read_bytes()[:-8] + b'BROKEN!!')
    (output / 'frame_000001/complete.json').unlink()
    final.unlink()
    try:
        execute(args.blender, blend, merge, directory)
    except RuntimeError:
        pass
    else:
        raise AssertionError('Corrupted input was accepted')
    assert not final.exists()
    assert 'content hash check' in (directory / 'merge.log').read_text()
    result['corrupted_input_rejected_before_publish'] = True
    result['pilot_checkpoint'] = checkpoint_case(args, blend)
    (args.work_dir / 'reliability_results.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


def checkpoint_case(args, blend):
    directory = args.work_dir / ('checkpoint_' + uuid.uuid4().hex[:8])
    directory.mkdir()
    output = directory / 'output'
    cfg = {'job_id': str(uuid.uuid4()), 'scene': 'Node Render diffuse', 'samples': 128,
           'nodes': NODES, 'manager_url': 'http://127.0.0.1:8080', 'project_key': 'checkpoint',
           'learning_mode': 'AUTO', 'mode': 'STILL', 'frame': 1, 'version': '0.4.4', 'readiness_timeout': .2}
    common = {'config': cfg, 'runtime': str(args.runtime.resolve()), 'output': str(output),
              'history_root': str(directory / 'shared'), 'resolution': [192, 128]}
    cfg['readiness_timeout'] = 90
    with ThreadPoolExecutor(max_workers=2) as executor:
        crashed = executor.submit(execute, args.blender, blend, dict(common, phase='crash_production', task_id='slot-0', identity=NODES[0]), directory)
        other = executor.submit(execute, args.blender, blend, dict(common, phase='samples', task_id='slot-1', identity=NODES[1]), directory)
        try:
            crashed.result()
        except RuntimeError:
            pass
        else:
            raise AssertionError('Production failure injection did not terminate the render')
        other.result()
    path = output / 'frame_000001/state.json'
    before = json.loads(path.read_text())['tickets']['slot-0']['checkpoints']['pilot']
    pilot_file = output / before['file']
    original_bytes = digest(pilot_file)
    execute(args.blender, blend, dict(common, phase='samples', task_id='slot-0', identity=NODES[1]), directory)
    after = json.loads(path.read_text())['tickets']['slot-0']['receipt']
    reused = next(part for part in after['parts'] if part['phase'] == 'pilot')
    produced = next(part for part in after['parts'] if part['phase'] == 'production')
    assert reused == before and digest(pilot_file) == original_bytes
    assert reused['producer_id'] == NODES[0]['id'] and produced['producer_id'] == NODES[1]['id']
    assert 'reused completed pilot samples' in (directory / 'slot-0.log').read_text()
    execute(args.blender, blend, dict(common, phase='merge', task_id='merge', identity=NODES[0]), directory)
    execute(args.blender, blend, dict(common, phase='reference', task_id='reference', identity=NODES[0]), directory)
    report = json.loads((output / 'frame_000001/performance.json').read_text())
    assert report['contributed_samples'] == 128
    result = {'bytes_reused': True, 'producer_attribution_preserved': True,
              'reassigned_production_only': True, 'sample_coverage': 128}
    result.update(compare_pixels(output / 'reference_final.png', output / report['output']))
    ignored = report.get('merge_method', {}).get('ignored_output_channels', [])
    result.update(compare_linear(output / 'reference_raw.exr', output / 'frame_000001/merged-linear.exr', ignored))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--blender', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, default=HERE.parents[1] / 'addon/node_render/runtime')
    parser.add_argument('--work-dir', type=Path, required=True)
    run(parser.parse_args())
