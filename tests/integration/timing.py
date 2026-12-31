import argparse
import json
from pathlib import Path
import sys
import time

import bpy


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / 'addon/node_render/runtime'))
from fixtures import make_scene
import exr


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
    args.output.mkdir(parents=True, exist_ok=True)
    scene = make_scene('multiple_layers')
    scene.render.resolution_x, scene.render.resolution_y = 512, 320
    scene.render.use_compositing = False
    scene.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.exr_codec = 'ZIP'
    scene.cycles.samples = 64
    scene.cycles.use_sample_subset = True
    scene.cycles.sample_offset = 0
    scene.cycles.sample_subset_length = 32
    start = time.perf_counter()
    bpy.ops.render.render(write_still=False)
    render_call = time.perf_counter() - start
    start = time.perf_counter()
    bpy.data.images['Render Result'].save_render(str(args.output / 'timing.exr'), scene=scene)
    save = time.perf_counter() - start
    metadata = exr.inspect(args.output / 'timing.exr')
    result = metadata['timing']
    assert result['usable_for_rates'] and len(result['layers']) == 2
    assert result['render_seconds'] <= render_call + result['aggregate_quantization_seconds']
    assert set(metadata['samples'].values()) == {64}
    result.update(blender=bpy.app.version_string, global_samples=64, subset_samples=32,
                  enabled_layers=2, resolution=[512, 320], render_call_seconds=render_call, save_seconds=save)
    (args.output / 'results.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print('TIMING_METADATA_PASSED', flush=True)


if __name__ == '__main__':
    main()
