import argparse
from pathlib import Path
import sys

import bpy
from mathutils import Vector


CASES = ('diffuse', 'glass', 'metallic', 'volume', 'transparent', 'dof',
         'motion_blur', 'multiple_layers', 'custom_aov', 'unsafe_pass', 'unsafe_adaptive', 'stereo', 'compositor_only',
         'light_passes', 'light_passes_exr', 'light_passes_layers', 'light_passes_denoise',
         'light_passes_zero', 'light_passes_black', 'layer_dot', 'multilayer_compositor', 'denoised_multilayer',
         'panoramic', 'orthographic', 'packed_texture', 'light_groups', 'multilayer_half')


def aim(obj, target):
    obj.rotation_euler = (Vector(target) - obj.location).to_track_quat('-Z', 'Y').to_euler()


def material(name, color, metallic=0, transmission=0):
    result = bpy.data.materials.new(name)
    result.use_nodes = True
    node = result.node_tree.nodes.get('Principled BSDF')
    node.inputs['Base Color'].default_value = (*color, 1)
    node.inputs['Metallic'].default_value = metallic
    node.inputs['Transmission Weight'].default_value = transmission
    node.inputs['Roughness'].default_value = .05 if transmission else .28
    return result


def make_scene(name):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = 'Node Render ' + name
    render = scene.render
    render.engine = 'CYCLES'
    render.resolution_x, render.resolution_y = 80, 64
    render.resolution_percentage = 100
    render.threads_mode, render.threads = 'FIXED', 4
    render.image_settings.file_format = 'PNG'
    render.image_settings.color_mode = 'RGBA'
    render.image_settings.color_depth = '8'
    render.use_sequencer = False
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 24
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.use_denoising = name in {'glass', 'light_passes_denoise', 'denoised_multilayer'}
    scene.cycles.seed = 913
    scene.cycles.max_bounces = 6
    scene.world = bpy.data.worlds.new('World')
    scene.world.use_nodes = True
    scene.world.node_tree.nodes.get('Background').inputs['Color'].default_value = (.2, .3, .5, 1)
    scene.world.node_tree.nodes.get('Background').inputs['Strength'].default_value = .3
    bpy.ops.mesh.primitive_plane_add(size=200)
    bpy.context.object.data.materials.append(material('Floor', (.5, .5, .5)))
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, location=(0, 0, 1))
    sphere = bpy.context.object
    sphere.name = 'Sphere'
    sphere.data.materials.append(material('Sphere', (.7, .18, .05), .6 if name == 'metallic' else 0, 1 if name in {'glass', 'light_passes_denoise'} else 0))
    for polygon in sphere.data.polygons:
        polygon.use_smooth = True
    bpy.ops.mesh.primitive_cube_add(size=1.3, location=(-1.7, .6, .65))
    bpy.context.object.data.materials.append(material('Cube', (.08, .3, .6)))
    bpy.ops.object.light_add(type='AREA', location=(2, -1, 5))
    light = bpy.context.object
    light.data.energy, light.data.size = 600, 3
    aim(light, (0, 0, 0))
    bpy.ops.object.camera_add(location=(5, -7, 3.5))
    scene.camera = bpy.context.object
    scene.camera.data.lens = 42
    aim(scene.camera, (0, 0, .8))
    layer = scene.view_layers[0]
    layer.name = 'Main'
    layer.use_pass_z = True
    layer.use_pass_normal = True
    layer.cycles.denoising_store_passes = True
    if name == 'volume':
        layer.cycles.use_pass_volume_direct = True
        layer.cycles.use_pass_volume_indirect = True
        bpy.ops.mesh.primitive_cube_add(size=3, location=(0, 0, 1.7))
        fog = bpy.data.materials.new('Fog')
        fog.use_nodes = True
        fog.node_tree.nodes.remove(fog.node_tree.nodes.get('Principled BSDF'))
        volume = fog.node_tree.nodes.new('ShaderNodeVolumePrincipled')
        volume.inputs['Density'].default_value = .12
        fog.node_tree.links.new(volume.outputs['Volume'], fog.node_tree.nodes.get('Material Output').inputs['Volume'])
        bpy.context.object.data.materials.append(fog)
    if name == 'transparent':
        render.film_transparent = True
    if name == 'dof':
        scene.camera.data.dof.use_dof = True
        scene.camera.data.dof.focus_object = sphere
        scene.camera.data.dof.aperture_fstop = .8
    if name == 'panoramic':
        scene.camera.data.type = 'PANO'
        scene.camera.data.panorama_type = 'EQUIRECTANGULAR'
    if name == 'orthographic':
        scene.camera.data.type = 'ORTHO'
        scene.camera.data.ortho_scale = 7
    if name == 'packed_texture':
        image = bpy.data.images.new('Packed fixture texture', width=8, height=8)
        image.pixels[:] = [value for index in range(64) for value in (index / 64, .2, 1 - index / 64, 1)]
        image.pack()
        tree = sphere.data.materials[0].node_tree
        texture = tree.nodes.new('ShaderNodeTexImage')
        texture.image = image
        tree.links.new(texture.outputs['Color'], tree.nodes['Principled BSDF'].inputs['Base Color'])
    if name == 'light_groups':
        group = layer.lightgroups.add(name='Key Light')
        light.lightgroup = group.name
    if name == 'motion_blur':
        render.use_motion_blur = True
        sphere.location.x = -1
        sphere.keyframe_insert(data_path='location', frame=1)
        sphere.location.x = 1
        sphere.keyframe_insert(data_path='location', frame=3)
        scene.frame_set(2)
    if name in {'multiple_layers', 'light_passes_layers', 'light_passes_exr', 'multilayer_compositor'}:
        scene.view_layers.new('Second')
    if name == 'layer_dot':
        layer.name = 'Main.With.Dot'
    if name == 'custom_aov':
        aov = layer.aovs.add()
        aov.name, aov.type = 'Custom', 'COLOR'
        node = sphere.data.materials[0].node_tree.nodes.new('ShaderNodeOutputAOV')
        node.aov_name = 'Custom'
        node.inputs['Color'].default_value = (.3, .1, .8, 1)
    if name == 'unsafe_pass':
        layer.use_pass_position = True
    if name.startswith('light_passes') or name == 'layer_dot':
        for enabled_layer in scene.view_layers:
            for family in ('diffuse', 'glossy', 'transmission'):
                for kind in ('direct', 'indirect'):
                    setattr(enabled_layer, 'use_pass_' + family + '_' + kind, True)
        if name in {'light_passes_zero', 'light_passes_black'}:
            for owner in bpy.data.materials:
                if owner.use_nodes and owner.node_tree.nodes.get('Principled BSDF'):
                    owner.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value = (0, .4 if name.endswith('zero') else 0, 0, 1)
    if name == 'unsafe_adaptive':
        scene.cycles.use_adaptive_sampling = True
    if name == 'stereo':
        render.use_multiview = True
    scene.use_nodes = True
    tree = scene.node_tree
    source = next(node for node in tree.nodes if node.type == 'R_LAYERS')
    destination = next(node for node in tree.nodes if node.type == 'COMPOSITE')
    glare = tree.nodes.new('CompositorNodeGlare')
    glare.glare_type = 'FOG_GLOW'
    tree.links.new(source.outputs['Image'], glare.inputs['Image'])
    tree.links.new(glare.outputs['Image'], destination.inputs['Image'])
    if name == 'compositor_only':
        tree.nodes.remove(source)
        color = tree.nodes.new('CompositorNodeRGB')
        color.outputs[0].default_value = (.2, .4, .8, 1)
        tree.links.new(color.outputs[0], destination.inputs['Image'])
    render.use_compositing = True
    if name in {'light_passes', 'light_passes_denoise', 'layer_dot'}:
        tree.links.new(source.outputs['DiffDir'], destination.inputs['Image'])
    if name in {'light_passes_exr', 'multilayer_compositor', 'denoised_multilayer', 'multilayer_half'}:
        render.image_settings.file_format = 'OPEN_EXR_MULTILAYER'
        render.image_settings.color_depth = '32'
        render.image_settings.exr_codec = 'ZIP'
    if name in {'light_passes_exr', 'multilayer_half'}:
        render.use_compositing = False
    if name == 'multilayer_half':
        render.image_settings.color_depth = '16'
        render.image_settings.exr_codec = 'PIZ'
    return scene


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
    args.output.mkdir(parents=True, exist_ok=True)
    for name in CASES:
        make_scene(name)
        bpy.ops.wm.save_as_mainfile(filepath=str(args.output / (name + '.blend')))


if __name__ == '__main__':
    main()
