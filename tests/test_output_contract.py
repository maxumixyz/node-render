import importlib.util
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'addon/node_render/runtime'


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, RUNTIME / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exr = load('output_contract_exr', 'exr.py')
exr_zip = load('output_contract_zip', 'exr_zip.py')


def channels(layer, name, components):
    return [f'{layer}.{name}.{component}' for component in components]


def scene(*layers, compositor=False, file_format='PNG', links=()):
    return NS(
        view_layers=[NS(name=name, use=True) for name in (layers or ('Main',))],
        use_nodes=compositor,
        render=NS(use_compositing=compositor, image_settings=NS(file_format=file_format)),
        node_tree=NS(links=list(links)),
    )


def link(layer, output):
    return NS(from_node=NS(type='R_LAYERS', layer=layer), from_socket=NS(name=output))


def attribute(name, kind, data):
    return name.encode() + b'\0' + kind.encode() + b'\0' + struct.pack('<I', len(data)) + data


def raw_exr(path, names, data):
    """Independent uncompressed scanline fixture; no production encoder used."""
    data = np.asarray(data, dtype='<f4')
    height, count, width = data.shape
    assert count == len(names)
    definitions = b''.join(name.encode() + b'\0' + struct.pack('<i4sii', 2, b'\0' * 4, 1, 1)
                           for name in names) + b'\0'
    window = struct.pack('<4i', 0, 0, width - 1, height - 1)
    header = struct.pack('<II', 20000630, 2)
    header += attribute('channels', 'chlist', definitions)
    header += attribute('compression', 'compression', b'\0')
    header += attribute('dataWindow', 'box2i', window)
    header += attribute('displayWindow', 'box2i', window)
    header += attribute('lineOrder', 'lineOrder', b'\0')
    for layer in sorted({name.rsplit('.', 2)[0] for name in names}):
        header += attribute('cycles.' + layer + '.samples', 'string', b'2')
    header += b'\0'
    blocks = [struct.pack('<iI', row, data[row].nbytes) + data[row].tobytes()
              for row in range(height)]
    offset = len(header) + 8 * height
    offsets = []
    for block in blocks:
        offsets.append(offset)
        offset += len(block)
    path.write_bytes(header + struct.pack('<' + 'Q' * height, *offsets) + b''.join(blocks))


class OutputContractTests(unittest.TestCase):
    def requirement(self, value, denoise=None):
        return exr.output_requirements(value, {} if denoise is None else denoise)

    def test_unused_light_nan_passes_have_no_beauty_dependency(self):
        names = channels('Main', 'Combined', 'RGBA')
        names += channels('Main', 'DiffDir', 'RGB')
        resolved = exr.resolve_output_channels(names, self.requirement(scene()))
        self.assertEqual(set(resolved['keep']), set(channels('Main', 'Combined', 'RGBA')))
        self.assertEqual(resolved['light_passes'], [])
        self.assertEqual(set(resolved['discarded']), set(channels('Main', 'DiffDir', 'RGB')))

    def test_existing_node_tree_does_not_activate_disabled_compositing(self):
        value = scene(compositor=True, links=[link('Main', 'DiffDir')])
        value.render.use_compositing = False
        contract = self.requirement(value)
        self.assertEqual(contract['mode'], 'beauty')
        self.assertEqual(contract['layers']['Main'], ['Combined'])

    def test_required_light_uses_matching_color_only(self):
        value = scene(compositor=True, links=[link('Main', 'DiffDir')])
        names = channels('Main', 'Combined', 'RGBA') + channels('Main', 'DiffDir', 'RGB')
        names += channels('Main', 'DiffCol', 'RGB') + channels('Main', 'GlossDir', 'RGB')
        resolved = exr.resolve_output_channels(names, self.requirement(value))
        self.assertEqual(resolved['light_passes'], ['DiffDir'])
        self.assertTrue(set(channels('Main', 'DiffCol', 'RGB')).issubset(resolved['keep']))
        self.assertTrue(set(channels('Main', 'GlossDir', 'RGB')).isdisjoint(resolved['keep']))

    def test_missing_required_light_color_fails_explicitly(self):
        value = scene(compositor=True, links=[link('Main', 'GlossInd')])
        names = channels('Main', 'Combined', 'RGBA') + channels('Main', 'GlossInd', 'RGB')
        with self.assertRaisesRegex(ValueError, 'Main.GlossCol'):
            exr.resolve_output_channels(names, self.requirement(value))

    def test_aliases_use_real_blender_pass_names(self):
        value = scene('Layer.With.Dot', compositor=True, links=[
            link('Layer.With.Dot', name) for name in ('Image', 'Noisy Image', 'Alpha', 'Depth', 'Env')])
        names = channels('Layer.With.Dot', 'Combined', 'RGBA')
        names += channels('Layer.With.Dot', 'Depth', 'Z') + channels('Layer.With.Dot', 'Env', 'RGB')
        resolved = exr.resolve_output_channels(names, self.requirement(value))
        self.assertEqual(set(resolved['keep']), set(names))
        self.assertNotIn('Layer.With.Dot.Depth.Z', resolved['finite'])
        self.assertIn('Layer.With.Dot.Combined.A', resolved['finite'])

    def test_denoising_guides_follow_selected_input_mode(self):
        available = channels('Main', 'Combined', 'RGBA')
        available += channels('Main', 'Denoising Albedo', 'RGB')
        available += channels('Main', 'Denoising Normal', 'XYZ')
        expected = {'RGB': set(), 'RGB_ALBEDO': {'Denoising Albedo'},
                    'RGB_ALBEDO_NORMAL': {'Denoising Albedo', 'Denoising Normal'}}
        for mode, guides in expected.items():
            with self.subTest(mode=mode):
                contract = self.requirement(scene(), {'Main': {'enabled': True, 'inputs': mode}})
                selected = exr.resolve_output_channels(available, contract)
                self.assertEqual({name.rsplit('.', 2)[1] for name in selected['keep']}, guides | {'Combined'})
                self.assertEqual(selected['finite'], selected['keep'])

    def test_normal_guides_require_xyz_not_rgb(self):
        contract = self.requirement(scene(), {'Main': {'enabled': True, 'inputs': 'RGB_ALBEDO_NORMAL'}})
        names = channels('Main', 'Combined', 'RGBA')
        names += channels('Main', 'Denoising Albedo', 'RGB') + channels('Main', 'Denoising Normal', 'RGB')
        with self.assertRaisesRegex(ValueError, 'Denoising Normal.X'):
            exr.resolve_output_channels(names, contract)

    def test_multiple_layers_are_conservatively_retained(self):
        names = channels('Main', 'Combined', 'RGBA') + channels('Second.Layer', 'Combined', 'RGBA')
        contract = self.requirement(scene('Main', 'Second.Layer'))
        self.assertEqual(set(exr.resolve_output_channels(names, contract)['keep']), set(names))

    def test_multilayer_preserves_enabled_aovs_and_data(self):
        names = channels('Main', 'Combined', 'RGBA') + channels('Main', 'my_color', 'RGBA')
        names += channels('Main', 'my_value', 'X') + channels('Main', 'Normal', 'XYZ')
        selected = exr.resolve_output_channels(names, self.requirement(scene(file_format='OPEN_EXR_MULTILAYER')))
        self.assertEqual(set(selected['keep']), set(names))
        self.assertTrue(set(channels('Main', 'Normal', 'XYZ')).isdisjoint(selected['finite']))

    def test_missing_alpha_or_unknown_required_pass_fails(self):
        with self.assertRaisesRegex(ValueError, 'Combined.A'):
            exr.resolve_output_channels(channels('Main', 'Combined', 'RGB'), self.requirement(scene()))
        value = scene(compositor=True, links=[link('Main', 'Unknown AOV')])
        with self.assertRaisesRegex(ValueError, 'Unknown AOV'):
            exr.resolve_output_channels(channels('Main', 'Combined', 'RGBA'), self.requirement(value))


class PixelContractTests(unittest.TestCase):
    def test_projection_happens_before_operation(self):
        names = sorted(channels('Main', 'Combined', 'RGBA') + channels('Main', 'DiffDir', 'RGB'))
        data = np.ones((2, len(names), 3), dtype=np.float32)
        for index, name in enumerate(names):
            if '.DiffDir.' in name:
                data[:, index, :] = np.nan
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source.exr', Path(directory) / 'output.exr'
            raw_exr(source, names, data)
            original = source.read_bytes()
            seen = []

            def operation(block, selected):
                seen.extend(selected)
                self.assertTrue(np.isfinite(block).all())
                self.assertTrue(all('.Combined.' in name for name in selected))

            exr_zip.transform(source, output, operation, keep_channels=channels('Main', 'Combined', 'RGBA'))
            self.assertTrue(seen)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(set(exr.inspect(output)['channels']), set(channels('Main', 'Combined', 'RGBA')))

    def test_validator_ignores_unused_nan_and_locates_required_nan(self):
        names = sorted(channels('Main', 'Combined', 'RGBA') + channels('Main', 'DiffDir', 'RGB'))
        data = np.ones((3, len(names), 4), dtype=np.float32)
        data[:, names.index('Main.DiffDir.R'), :] = np.nan
        contract = exr.output_requirements(scene(), {})
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {'exr_zip': exr_zip}):
            source = Path(directory) / 'production.exr'
            raw_exr(source, names, data)
            result = exr.validate_output_pixels(source, contract)
            self.assertIn('Main.DiffDir.R', result['ignored_channels'])
            data[2, names.index('Main.Combined.R'), 3] = np.nan
            raw_exr(source, names, data)
            with self.assertRaisesRegex(exr.NonFinitePassError, r'Main.Combined.R.*x=3, y=2.*production.exr'):
                exr.validate_output_pixels(source, contract)

    def test_failed_transform_preserves_existing_output_and_source(self):
        names = channels('Main', 'Combined', 'RGBA')
        data = np.ones((1, 4, 1), dtype=np.float32)
        data[0, 0, 0] = np.inf
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source.exr', Path(directory) / 'output.exr'
            raw_exr(source, names, data)
            original = source.read_bytes()
            output.write_bytes(b'prior valid publication')
            with self.assertRaises(exr.NonFinitePassError):
                exr_zip.transform(source, output, exr._pixel_validator(names, source))
            self.assertEqual(output.read_bytes(), b'prior valid publication')
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_finite_light_inputs_cannot_overflow_silently(self):
        names = channels('Main', 'DiffDir', 'RGB') + channels('Main', 'DiffCol', 'RGB')
        data = np.full((1, len(names), 1), 1e20, dtype=np.float32)
        self.assertTrue(np.isfinite(data).all())
        with self.assertRaisesRegex(ValueError, 'multiply.*Main.DiffDir'):
            exr_zip.light_transform('multiply')(data, names)

    def test_merge_never_overwrites_an_input(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {'_cycles': NS(), 'exr_zip': exr_zip}):
            source = Path(directory) / 'same.exr'
            source.write_bytes(b'immutable sample')
            with self.assertRaisesRegex(ValueError, 'must not overwrite'):
                exr.merge_images([source], source, scene())
            self.assertEqual(source.read_bytes(), b'immutable sample')


if __name__ == '__main__':
    unittest.main()
