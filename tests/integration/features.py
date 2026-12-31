import argparse
import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import make_scene


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon/node_render/runtime'))
    from compat import scene_context, inspect_scene
    from core.learning import _canonical, _normalise, feature_change, history_context

    scene = make_scene('diffuse')
    bpy.context.view_layer.update()
    context = lambda: scene_context(scene, 'feature-fixture')
    base = context()
    results = {}

    def compare(name, expected):
        current = context()
        change = feature_change(base['features'], current['features'])
        assert change['changed'] == expected, (name, change)
        assert current['scene_key'] == base['scene_key']
        assert current['settings_key'] == base['settings_key']
        results[name] = change

    sphere = bpy.data.objects['Sphere']
    bsdf = sphere.data.materials[0].node_tree.nodes['Principled BSDF']
    original = bsdf.inputs['Roughness'].default_value
    bsdf.inputs['Roughness'].default_value = original + .02
    compare('small_material_animation', False)
    bsdf.inputs['Roughness'].default_value = .95
    compare('large_material_change', True)
    bsdf.inputs['Roughness'].default_value = original
    light = next(obj for obj in scene.objects if obj.type == 'LIGHT')
    energy = light.data.energy
    light.data.energy = energy * 1.03
    compare('small_light_animation', False)
    light.data.energy = energy * 3
    compare('large_light_change', True)
    light.data.energy = energy
    sphere.scale *= 3
    bpy.context.view_layer.update()
    compare('large_geometry_scale', True)
    sphere.scale /= 3
    bpy.context.view_layer.update()
    scene.camera.location.x += .01
    bpy.context.view_layer.update()
    compare('small_camera_animation', False)
    scene.camera.location.x += 20
    bpy.context.view_layer.update()
    compare('large_camera_cut', True)
    scene.camera.location.x -= 20.01
    bpy.context.view_layer.update()
    scene.camera.data.dof.use_dof = True
    compare('dof_enabled', True)
    base = context()
    scene.camera.data.dof.aperture_fstop *= .4
    compare('large_dof_change', True)
    scene.camera.data.dof.use_dof = False

    for index in range(160):
        owner = bpy.data.materials.new('Bounded material %d' % index)
        owner.use_nodes = True
        sphere.data.materials.append(owner)
    large = context()
    size = len(json.dumps(large, ensure_ascii=True).encode())
    assert size < 55000, size
    assert len(large['features']['material_parameters']) <= 508
    observation = history_context(large, 'feature-fixture', 'logical-node', 'profile-key')
    observation.update(event_id='fixture-event', job_id='fixture-job', samples=128,
                       timing_version=2, render_call_seconds=2, sampling_seconds=1.9,
                       io_seconds=.1, timing_source='cycles-exr', timestamp=1, phase='production')
    record_size = len(_canonical(_normalise(observation)))
    assert record_size < 65536
    results['bounded_features'] = {'context_bytes': size, 'all_numeric_parameters': large['features']['material_parameter_count'],
                                  'stored_entries': len(large['features']['material_parameters']),
                                  'validated_observation_bytes': record_size}
    results['cooperative_eligible'] = inspect_scene(scene)['supported']
    assert results['cooperative_eligible']
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    print('FEATURE_CHECKS_PASSED', flush=True)


if __name__ == '__main__':
    main()
