import argparse
import json
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[1] / 'addon/node_render/runtime'
CASES = ('diffuse', 'glass', 'metallic', 'volume', 'transparent', 'dof', 'motion_blur', 'zero_channels', 'black')
LIGHT_PASSES = ('DiffDir', 'DiffInd', 'GlossDir', 'GlossInd', 'TransDir', 'TransInd')


def render(output):
    import bpy
    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(RUNTIME))
    from fixtures import make_scene
    import exr
    import exr_zip

    for case in CASES:
        scene = make_scene(case if case not in {'zero_channels', 'black'} else 'diffuse')
        directory = output / case
        directory.mkdir(parents=True, exist_ok=True)
        scene.cycles.samples = 32
        scene.cycles.use_denoising = False
        scene.render.use_compositing = False
        scene.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
        scene.render.image_settings.color_depth = '32'
        scene.render.image_settings.exr_codec = 'ZIP'
        if case in {'zero_channels', 'black'}:
            for material in bpy.data.materials:
                if material.use_nodes:
                    node = material.node_tree.nodes.get('Principled BSDF')
                    if node:
                        node.inputs['Base Color'].default_value = (0, .4 if case == 'zero_channels' else 0, 0, 1)
        for layer in scene.view_layers:
            for component in ('diffuse', 'glossy', 'transmission'):
                for kind in ('direct', 'indirect', 'color'):
                    setattr(layer, 'use_pass_' + component + '_' + kind, True)
        scene.render.filepath = str(directory / 'reference.exr')
        bpy.ops.render.render(write_still=True)
        scene.cycles.use_sample_subset = True
        for name, offset, length in (('a', 0, 7), ('b', 7, 25)):
            scene.cycles.sample_offset = offset
            scene.cycles.sample_subset_length = length
            scene.render.filepath = str(directory / (name + '.exr'))
            bpy.ops.render.render(write_still=True)
            exr.inspect(directory / (name + '.exr'), length, total=32, patch=True)
        exr.merge_images([directory / 'a.exr', directory / 'b.exr'], directory / 'corrected.exr', scene)
        exr.inspect(directory / 'corrected.exr', expected=32)
        exr_zip.transform(directory / 'a.exr', directory / 'roundtrip.exr')
        print('LIGHT_PASS_CASE', case, flush=True)


def compare(directory):
    import numpy as np
    import OpenEXR

    def read(name):
        with OpenEXR.File(str(directory / name), separate_channels=True) as image:
            return {key: value.pixels.copy().astype(np.float64) for key, value in image.channels().items()}

    reference, left, right, actual, roundtrip = [read(name + '.exr') for name in ('reference', 'a', 'b', 'corrected', 'roundtrip')]
    assert set(actual) == set(reference)
    assert all(np.array_equal(left[name], roundtrip[name]) for name in left)
    for name, value in actual.items():
        relative = 2e-5 if name.rsplit('.', 2)[-2] in LIGHT_PASSES else 5e-6
        assert np.isfinite(value).all()
        assert np.allclose(value, reference[name], rtol=relative, atol=5e-6), (directory.name, name)
    differences = []
    for name in LIGHT_PASSES:
        keys = ['Main.' + name + '.' + component for component in 'RGB']
        ref = np.stack([reference[key] for key in keys], axis=-1)
        naive = np.stack([(7 * left[key] + 25 * right[key]) / 32 for key in keys], axis=-1)
        corrected = np.stack([actual[key] for key in keys], axis=-1)
        differences.append({'pass': name, 'naive_max_abs': float(np.abs(naive - ref).max()),
                            'corrected_max_abs': float(np.abs(corrected - ref).max())})
    return {'case': directory.name, 'channels': len(reference), 'zip_roundtrip_exact': True,
            'all_channels_equivalent': True, 'passes': differences}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--blender', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--render', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else None)
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.render:
        render(args.output)
        return
    if args.blender is None:
        parser.error('--blender is required')
    with (args.output / 'render.log').open('w', encoding='utf-8') as stream:
        subprocess.run([str(args.blender), '-b', '--factory-startup', '--disable-autoexec', '-t', '4', '--python-exit-code', '1',
                        '--python', str(Path(__file__).resolve()), '--', '--render', '--output', str(args.output)],
                       stdout=stream, stderr=subprocess.STDOUT, check=True, timeout=300)
    results = [compare(args.output / case) for case in CASES]
    assert max(row['naive_max_abs'] for item in results for row in item['passes']) > .01
    report = {'version': '0.4.5', 'blender': '4.4.3', 'total_samples': 32,
              'intervals': [{'offset': 0, 'length': 7}, {'offset': 7, 'length': 25}],
              'same_global_sample_sequence': True, 'linear_atol': 5e-6,
              'linear_rtol': 5e-6, 'normalized_light_rtol': 2e-5, 'cases': results}
    (args.output / 'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('LIGHT_PASS_PROOF_PASSED', len(results))


if __name__ == '__main__':
    main()
