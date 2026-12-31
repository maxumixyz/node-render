import importlib.util
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace as NS
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exr = load('exr_contracts', ROOT / 'addon/node_render/runtime/exr.py')
compat = load('compat_contracts', ROOT / 'addon/node_render/compat.py')


def attribute(name, kind, data):
    return name.encode() + b'\0' + kind.encode() + b'\0' + struct.pack('<I', len(data)) + data


class MetadataTests(unittest.TestCase):
    def test_native_duration_precision(self):
        self.assertEqual(exr.parse_duration('03:05.27'), 185.27)
        self.assertEqual(exr.parse_duration('01:03:05.27'), 3785.27)
        for malformed in (None, 4.5, '-01:00', '01:73.00', '03:05.2s', 'nan'):
            self.assertIsNone(exr.parse_duration(malformed))

    def test_multilayer_timing_is_summed_with_quantization(self):
        raw = {'Main': {'render_time': '00:03.24', 'total_time': '00:03.25', 'synchronization_time': '00:00.00'},
               'Second': {'render_time': '00:02.65', 'total_time': '00:02.65', 'synchronization_time': '00:00.00'}}
        summary = exr.timing_summary(raw, raw)
        self.assertTrue(summary['usable_for_rates'])
        self.assertAlmostEqual(summary['render_seconds'], 5.89)
        self.assertEqual(summary['aggregate_quantization_seconds'], .02)
        del raw['Main']['render_time']
        self.assertFalse(exr.timing_summary(raw, raw)['available'])

    def test_sub_resolution_timing_is_not_sampling_measurement(self):
        for duration in ('00:00.00', '00:00.09'):
            values = {'Main': dict(render_time=duration, total_time=duration, synchronization_time='00:00.00')}
            timing = exr.timing_summary(values, ['Main'])
            self.assertFalse(timing['usable_for_rates'])
            self.assertIsNotNone(timing['reason'])

    def test_subset_metadata_patch_keeps_data_positions_and_timing(self):
        channels = b'Main.With.Dot.Combined.R\0' + struct.pack('<i4sii', 2, b'\0' * 4, 1, 1) + b'\0'
        header = struct.pack('<II', 20000630, 2)
        header += attribute('channels', 'chlist', channels)
        header += attribute('dataWindow', 'box2i', struct.pack('<4i', 0, 0, 3, 2))
        header += attribute('cycles.Main.With.Dot.samples', 'string', b'128')
        for field, value in [('render_time', b'00:01.20'), ('total_time', b'00:01.30'), ('synchronization_time', b'00:00.10')]:
            header += attribute('cycles.Main.With.Dot.' + field, 'string', value)
        header += b'\0'
        sentinel = bytes(range(256))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'metadata.exr'
            path.write_bytes(header + sentinel)
            metadata = exr.inspect(path, expected=7, total=128, patch=True, dimensions=(4, 3))
            self.assertEqual(metadata['samples'], {'Main.With.Dot': 7})
            self.assertEqual(metadata['timing']['render_seconds'], 1.2)
            self.assertEqual(path.stat().st_size, len(header) + len(sentinel))
            self.assertEqual(path.read_bytes()[len(header):], sentinel)
            with self.assertRaises(ValueError):
                exr.inspect(path, expected=8, total=128, patch=True)

    def test_interval_coverage_rejects_gaps_and_duplicates(self):
        exr.validate_intervals([{'offset': 7, 'length': 25}, {'offset': 0, 'length': 7}], 32)
        for parts in ([{'offset': 0, 'length': 7}, {'offset': 8, 'length': 24}],
                      [{'offset': 0, 'length': 7}, {'offset': 0, 'length': 25}],
                      [{'offset': 0, 'length': 31}]):
            with self.assertRaises(ValueError):
                exr.validate_intervals(parts, 32)


class CompatibilityTests(unittest.TestCase):
    def scene(self):
        layer = NS(name='Main', use=True, use_pass_combined=True, cycles=NS(), aovs=[], lightgroups=[])
        return NS(render=NS(engine='CYCLES', image_settings=NS(file_format='PNG')),
                  cycles=NS(), view_layers=[layer], objects=[], use_nodes=False)

    def test_corrected_light_passes_are_eligible(self):
        scene = self.scene()
        scene.view_layers[0].use_pass_diffuse_direct = True
        self.assertTrue(compat.inspect_scene(scene, (4, 4, 3))['supported'])

    def test_native_only_data_are_preserved_by_fallback(self):
        for attribute in ('use_pass_position', 'use_pass_vector', 'use_pass_cryptomatte_object'):
            scene = self.scene()
            setattr(scene.view_layers[0], attribute, True)
            self.assertFalse(compat.inspect_scene(scene, (4, 4, 3))['supported'])
        scene = self.scene()
        scene.render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
        scene.use_nodes = True
        scene.node_tree = NS(nodes=[NS(type='R_LAYERS', layer='Main')])
        self.assertIn('multilayer_compositor', compat.inspect_scene(scene, (4, 4, 3))['codes'])

    def test_new_blender_family_routes_native(self):
        self.assertIn('blender_version', compat.inspect_scene(self.scene(), (4, 5, 0))['codes'])

    def test_native_multilayer_encoding_is_retained(self):
        scene = self.scene()
        scene.render.image_settings = NS(file_format='OPEN_EXR_MULTILAYER', color_depth='16', exr_codec='PIZ')
        self.assertIn('multilayer_encoding', compat.inspect_scene(scene, (4, 4, 3))['codes'])
        scene.render.image_settings.color_depth = '32'
        scene.render.image_settings.exr_codec = 'ZIP'
        self.assertTrue(compat.inspect_scene(scene, (4, 4, 3))['supported'])

    def test_missing_or_inactive_composite_uses_native_result(self):
        scene = self.scene()
        scene.use_nodes = True
        layer = NS(type='R_LAYERS', layer='Main')
        output = NS(type='COMPOSITE', is_active_output=False, inputs=[NS(is_linked=True)])
        scene.node_tree = NS(nodes=[layer, output])
        self.assertIn('compositor_output', compat.inspect_scene(scene, (4, 4, 3))['codes'])
        output.is_active_output = True
        self.assertTrue(compat.inspect_scene(scene, (4, 4, 3))['supported'])
        output.inputs[0].is_linked = False
        self.assertIn('compositor_output', compat.inspect_scene(scene, (4, 4, 3))['codes'])


if __name__ == '__main__':
    unittest.main()
