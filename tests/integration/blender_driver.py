import json
from pathlib import Path
import sys

import bpy


def main():
    payload = json.loads(Path(sys.argv[sys.argv.index('--') + 1]).read_text(encoding='utf-8'))
    scene = bpy.context.scene
    cfg = payload['config']
    scene.cycles.samples = cfg['samples']
    scene.frame_set(cfg['frame'])
    if payload.get('resolution'):
        scene.render.resolution_x, scene.render.resolution_y = payload['resolution']
    if payload.get('camera_cut'):
        scene.camera.location.x += 40
        scene.camera.rotation_euler.z += 1
        bpy.context.view_layer.update()
    root = Path(payload['output'])
    root.mkdir(parents=True, exist_ok=True)
    if payload['phase'] == 'reference':
        scene.render.filepath = str(root / ('reference_final' + scene.render.file_extension))
        bpy.ops.render.render(write_still=True)
        scene.render.use_compositing = False
        scene.render.use_sequencer = False
        scene.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
        scene.render.image_settings.color_depth = '32'
        scene.render.image_settings.exr_codec = 'ZIP'
        scene.cycles.use_denoising = False
        scene.cycles.use_sample_subset = False
        scene.render.filepath = str(root / 'reference_raw.exr')
        bpy.ops.render.render(write_still=True)
        return
    sys.path.insert(0, payload['runtime'])
    import worker
    worker.HERE = Path(payload['history_root']) / 'addon' / 'runtime'
    if payload.get('profile_revision') and payload['identity']['id'] == cfg['nodes'][1]['id']:
        original_profile = worker.hardware_profile
        def revised_profile(current_scene):
            profile, unused_key = original_profile(current_scene)
            profile['integration_test_revision'] = payload['profile_revision']
            return profile, worker.digest_json(profile)
        worker.hardware_profile = revised_profile
    scene.render.filepath = str(root / 'output')
    phase = payload['phase']
    if phase == 'crash':
        def fail_before_render(*args, **kwargs):
            raise RuntimeError('Injected integration-test failure after slot claim')
        worker._subset = fail_before_render
        phase = 'samples'
    elif phase == 'crash_production':
        original_subset = worker._subset
        def fail_production(scene, root, attempt, name, *args, **kwargs):
            if name == 'production':
                raise RuntimeError('Injected integration-test failure after reusable pilot checkpoint')
            return original_subset(scene, root, attempt, name, *args, **kwargs)
        worker._subset = fail_production
        phase = 'samples'
    worker.run(cfg, phase, payload['task_id'], identity=payload['identity'])


if __name__ == '__main__':
    main()
