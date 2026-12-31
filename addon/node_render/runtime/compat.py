import hashlib
import json
import math


NONLINEAR_PASSES = (
    'use_pass_diffuse_direct',
    'use_pass_diffuse_indirect',
    'use_pass_glossy_direct',
    'use_pass_glossy_indirect',
    'use_pass_transmission_direct',
    'use_pass_transmission_indirect',
)

SAFE_DENOISE_INPUTS = {'RGB', 'RGB_ALBEDO', 'RGB_ALBEDO_NORMAL'}
SAFE_DENOISE_PREFILTERS = {'NONE', 'FAST', 'ACCURATE'}
SAFE_DENOISE_QUALITIES = {'HIGH', 'BALANCED', 'FAST'}


def _get(value, name, default=None):
    return getattr(value, name, default)


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def _version():
    try:
        import bpy
        return tuple(bpy.app.version)
    except ImportError:
        return (0, 0, 0)


def _node_trees(tree, inside_group=False, visited=None):
    if tree is None:
        return
    visited = set() if visited is None else visited
    marker = (id(tree), inside_group)
    if marker in visited:
        return
    visited.add(marker)
    for node in _get(tree, 'nodes', ()):
        yield node, inside_group
        if _get(node, 'type') == 'GROUP':
            yield from _node_trees(_get(node, 'node_tree'), True, visited)


def denoise_settings(scene):
    cycles = _get(scene, 'cycles')
    return {
        'enabled': bool(_get(cycles, 'use_denoising', False)),
        'denoiser': _get(cycles, 'denoiser', 'OPENIMAGEDENOISE'),
        'prefilter': _get(cycles, 'denoising_prefilter', 'ACCURATE'),
        'quality': _get(cycles, 'denoising_quality', 'HIGH'),
        'input_passes': _get(cycles, 'denoising_input_passes', 'RGB_ALBEDO_NORMAL'),
    }


def inspect_scene(scene, version=None):
    """Return cooperative-render eligibility without changing the scene."""
    version = tuple(version or _version())
    reasons = []
    codes = []

    def reject(code, message):
        if code not in codes:
            codes.append(code)
            reasons.append(message)

    if version[:2] != (4, 4):
        reject('blender_version', 'Cooperative samples currently support Blender 4.4.x; this version uses whole-frame rendering.')
    render = _get(scene, 'render')
    cycles = _get(scene, 'cycles')
    if _get(render, 'engine') != 'CYCLES' or cycles is None:
        reject('render_engine', 'This render engine uses whole-frame rendering.')
    if _get(render, 'use_border', False):
        reject('render_border', 'Render regions retain their original behavior through whole-frame rendering.')
    if _get(render, 'use_multiview', False):
        reject('multiview', 'Stereo and multiview output use whole-frame rendering.')
    if _get(render, 'use_stamp', False):
        reject('render_stamp', 'Render stamps must be applied by the original whole-frame render.')
    if _get(render, 'use_freestyle', False):
        reject('freestyle', 'Freestyle output uses whole-frame rendering.')
    if _get(cycles, 'use_adaptive_sampling', False):
        reject('adaptive_sampling', 'Adaptive sampling is preserved through whole-frame rendering.')
    if float(_get(cycles, 'time_limit', 0) or 0) > 0:
        reject('time_limit', 'The scene render time limit is preserved through whole-frame rendering.')
    if _get(cycles, 'use_sample_subset', False):
        reject('existing_subset', 'The scene already selects a sample subset; whole-frame rendering preserves that selection.')
    if _get(cycles, 'use_guiding', False):
        reject('path_guiding', 'Path guiding uses whole-frame rendering to preserve its learned distribution.')
    if _get(cycles, 'shading_system', False):
        reject('osl', 'OSL scenes use whole-frame rendering and require a compatible worker configuration.')

    sequence = _get(scene, 'sequence_editor')
    strips = _get(sequence, 'strips', _get(sequence, 'sequences', ()))
    if _get(render, 'use_sequencer', False) and sequence is not None and len(strips):
        reject('sequencer', 'Video Sequencer output uses whole-frame rendering.')

    layers = [layer for layer in _get(scene, 'view_layers', ()) if _get(layer, 'use', True)]
    if not layers:
        reject('view_layers', 'The scene has no enabled view layer.')
    for layer in layers:
        layer_cycles = _get(layer, 'cycles')
        label = _get(layer, 'name', 'View Layer')
        if int(_get(layer, 'samples', 0) or 0) > 0 and _get(cycles, 'use_layer_samples', 'USE') != 'IGNORE':
            reject('layer_samples', 'View-layer sample overrides use whole-frame rendering.')
        if _get(layer, 'use_pass_position', False):
            reject('position_pass', 'The Position pass requires whole-frame rendering.')
        if _get(layer, 'use_pass_vector', False):
            reject('vector_pass', 'The Vector pass requires whole-frame rendering.')
        if any(_get(layer, name, False) for name in ('use_pass_cryptomatte_object', 'use_pass_cryptomatte_material', 'use_pass_cryptomatte_asset')):
            reject('cryptomatte', 'Cryptomatte requires whole-frame rendering to preserve IDs and coverage.')
        if _get(layer_cycles, 'use_pass_shadow_catcher', False):
            reject('shadow_catcher', 'Shadow-catcher output requires whole-frame rendering.')
        if _get(layer_cycles, 'pass_debug_sample_count', False):
            reject('sample_count_pass', 'The Sample Count pass requires whole-frame rendering.')
        if not _get(layer, 'use_pass_combined', True):
            reject('combined_disabled', f'{label} has Combined disabled; it uses whole-frame rendering.')
        for aov in _get(layer, 'aovs', ()):
            name = _get(aov, 'name', '')
            reserved = name in {'Depth', 'IndexMA', 'IndexOB', 'DiffDir', 'DiffInd', 'DiffCol', 'GlossDir', 'GlossInd', 'GlossCol', 'TransDir', 'TransInd', 'TransCol'} or name.startswith(('Crypto', 'Debug BVH', 'Debug Ray', 'Debug Render Time', 'Debug Sample Count'))
            if '.' in name or reserved:
                reject('custom_pass_name', 'This custom AOV name has special meaning to the EXR merger; whole-frame rendering preserves it.')
        if any('.' in _get(group, 'name', '') for group in _get(layer, 'lightgroups', ())):
            reject('lightgroup_name', 'Light-group names containing a dot use whole-frame rendering.')

    if any(_get(obj, 'type') not in {'LIGHT', 'CAMERA', 'EMPTY'} and _get(obj, 'is_shadow_catcher', False) and not _get(obj, 'hide_render', False) for obj in _get(scene, 'objects', ())):
        reject('shadow_catcher', 'Shadow-catcher objects use whole-frame rendering.')

    denoise = denoise_settings(scene)
    image_settings = _get(render, 'image_settings')
    if _get(image_settings, 'file_format') == 'OPEN_EXR_MULTILAYER' and (_get(image_settings, 'color_depth', '32') != '32' or _get(image_settings, 'exr_codec', 'ZIP') != 'ZIP'):
        reject('multilayer_encoding', 'This multilayer EXR encoding uses whole-frame rendering to preserve its requested precision and compression.')
    if _get(_get(render, 'image_settings'), 'file_format') == 'OPEN_EXR_MULTILAYER' and _get(scene, 'use_nodes', False) and _get(render, 'use_compositing', True):
        reject('multilayer_compositor', 'Multilayer EXR with compositing uses whole-frame rendering to preserve the Composite pass.')
    if denoise['enabled']:
        if _get(_get(render, 'image_settings'), 'file_format') == 'OPEN_EXR_MULTILAYER':
            reject('denoised_multilayer', 'Denoised multilayer EXR uses whole-frame rendering to retain all original passes.')
        if denoise['denoiser'] != 'OPENIMAGEDENOISE':
            reject('denoiser', 'This denoiser is preserved through whole-frame rendering; cooperative output uses OpenImageDenoise.')
        if denoise['input_passes'] not in SAFE_DENOISE_INPUTS or denoise['prefilter'] not in SAFE_DENOISE_PREFILTERS or denoise['quality'] not in SAFE_DENOISE_QUALITIES:
            reject('denoise_settings', 'These denoiser settings require whole-frame rendering.')

    tree = _get(scene, 'node_tree') if _get(scene, 'use_nodes', False) and _get(render, 'use_compositing', True) else None
    enabled_names = {_get(layer, 'name', '') for layer in layers}
    has_render_layers = False
    for node, inside_group in _node_trees(tree):
        kind = _get(node, 'type')
        if kind == 'R_LAYERS':
            has_render_layers = True
            if _get(node, 'mute', False):
                reject('muted_render_layers', 'Muted Render Layers nodes use whole-frame rendering to preserve their output.')
            other_scene = _get(node, 'scene')
            if other_scene is not None and other_scene != scene:
                reject('foreign_scene_compositor', 'The compositor references another scene and uses whole-frame rendering.')
            if inside_group:
                reject('group_render_layers', 'Render Layers inside compositor groups use whole-frame rendering.')
            name = _get(node, 'layer', '')
            if name and name not in enabled_names:
                reject('compositor_layer', 'The compositor references a disabled or missing view layer.')
        elif kind == 'OUTPUT_FILE' and not _get(node, 'mute', False):
            reject('compositor_file_output', 'Compositor File Output nodes use whole-frame rendering to preserve their outputs.')
        elif kind == 'DENOISE':
            if _get(node, 'prefilter', 'ACCURATE') not in SAFE_DENOISE_PREFILTERS:
                reject('compositor_denoise', 'This compositor denoise mode uses whole-frame rendering.')
    if tree is not None and not has_render_layers:
        reject('compositor_only', 'The compositor has no Render Layers input and uses whole-frame rendering.')
    if tree is not None:
        connected_output = any(
            _get(node, 'type') == 'COMPOSITE' and _get(node, 'is_active_output', True)
            and not _get(node, 'mute', False) and len(_get(node, 'inputs', ()))
            and _get(node.inputs[0], 'is_linked', False)
            for node in _get(tree, 'nodes', ()))
        if not connected_output:
            reject('compositor_output', 'The compositor has no active connected Composite output; whole-frame rendering preserves its native result.')

    return {'supported': not reasons, 'reasons': reasons, 'codes': codes}


def _number(value, default=0.0):
    try:
        value = float(value)
        return round(value, 6) if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


def _vector(value, count, default):
    try:
        values = list(value)
        if len(values) != count:
            return list(default)
        return [_number(item) for item in values]
    except TypeError:
        return list(default)


def _attributes(value, names):
    result = {}
    for name in names:
        item = _get(value, name)
        if isinstance(item, (str, int, bool)):
            result[name] = item
        elif isinstance(item, float):
            result[name] = _number(item)
    return result


def _material_identity(material):
    tree = _get(material, 'node_tree')
    nodes = []
    links = []
    for node in _get(tree, 'nodes', ()):
        image = _get(node, 'image')
        nodes.append((
            _get(node, 'name', ''), _get(node, 'bl_idname', ''),
            _get(_get(node, 'node_tree'), 'name', ''),
            _get(image, 'name', ''), _get(image, 'source', ''),
        ))
    for link in _get(tree, 'links', ()):
        links.append((
            _get(_get(link, 'from_node'), 'name', ''),
            _get(_get(link, 'from_socket'), 'identifier', ''),
            _get(_get(link, 'to_node'), 'name', ''),
            _get(_get(link, 'to_socket'), 'identifier', ''),
        ))
    return (_get(material, 'name', ''), bool(_get(material, 'use_nodes', False)), sorted(nodes), sorted(links))


def _numeric(value):
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, str) or value is None:
        return None
    try:
        values = list(value)
    except TypeError:
        return None
    if 1 <= len(values) <= 4 and all(isinstance(item, (int, float)) for item in values):
        return [_number(item) for item in values]
    return None


def _shader_nodes(tree, path='', visited=None):
    if tree is None:
        return
    visited = set() if visited is None else visited
    identity = id(tree)
    if identity in visited:
        return
    visited.add(identity)
    for node in _get(tree, 'nodes', ()):
        node_path = path + '/' + _get(node, 'name', '')
        yield node_path, node
        if _get(node, 'type') == 'GROUP':
            yield from _shader_nodes(_get(node, 'node_tree'), node_path, visited)


def _material_features(materials, limit=448):
    entries = []
    structure = []
    important = ('Roughness', 'Metallic', 'Transmission', 'Subsurface', 'Density', 'Alpha', 'IOR', 'Weight')
    for owner in materials:
        owner_name = str(_get(owner, 'id_type', type(owner).__name__)) + ':' + _get(owner, 'name_full', _get(owner, 'name', ''))
        structure.append((owner_name, _material_identity(owner)))
        for path, node in _shader_nodes(_get(owner, 'node_tree')):
            if _get(node, 'type') == 'GROUP':
                structure.append((owner_name, path, _material_identity(node)))
            structure.append((owner_name, path, _get(node, 'bl_idname', ''),
                              _attributes(node, ('mute', 'operation', 'blend_type', 'distribution',
                                                 'noise_dimensions', 'voronoi_dimensions', 'feature',
                                                 'distance', 'wave_type', 'bands_direction', 'subsurface_method'))))
            sockets = [('input', socket) for socket in _get(node, 'inputs', ()) if not _get(socket, 'is_linked', False)]
            if _get(node, 'type') in {'VALUE', 'RGB'}:
                sockets += [('output', socket) for socket in _get(node, 'outputs', ())]
            for direction, socket in sockets:
                value = _numeric(_get(socket, 'default_value'))
                if value is None:
                    continue
                name = _get(socket, 'identifier', _get(socket, 'name', ''))
                key = _digest([owner_name, path, direction, name])[:20]
                semantic = _get(node, 'bl_idname', '') + ':' + name
                priority = 0 if any(term in name for term in important) else 1
                entries.append((priority, key, semantic, value))
    entries.sort(key=lambda item: (item[0], item[1]))
    selected = {'socket:' + key: value for _, key, _, value in entries[:limit]}
    aggregates = {}
    for _, _, semantic, value in entries[limit:]:
        aggregates.setdefault(semantic, []).append(value if isinstance(value, list) else [value])
    for semantic in sorted(aggregates, key=lambda item: _digest(item))[:20]:
        rows = aggregates[semantic]
        length = min(map(len, rows))
        columns = [[row[index] for row in rows] for index in range(length)]
        label = _digest(semantic)[:16]
        for statistic, reducer in (('mean', lambda values: sum(values) / len(values)), ('minimum', min), ('maximum', max)):
            selected['aggregate:' + label + ':' + statistic] = [_number(reducer(column)) for column in columns]
    return _digest(structure), selected, len(entries), min(len(entries), limit)


def scene_context(scene, project_key):
    """Build stable history keys plus inexpensive shot-change features."""
    render = _get(scene, 'render')
    cycles = _get(scene, 'cycles')
    percentage = int(_get(render, 'resolution_percentage', 100))
    width = max(1, int(_get(render, 'resolution_x', 1)) * percentage // 100)
    height = max(1, int(_get(render, 'resolution_y', 1)) * percentage // 100)
    camera = _get(scene, 'camera')
    camera_data = _get(camera, 'data')
    matrix = _get(camera, 'matrix_world')
    if matrix is not None:
        position = _vector(matrix.translation, 3, (0, 0, 0))
        rotation = _vector(matrix.to_quaternion(), 4, (1, 0, 0, 0))
    else:
        position = _vector(_get(camera, 'location', (0, 0, 0)), 3, (0, 0, 0))
        rotation = _vector(_get(camera, 'rotation_quaternion', (1, 0, 0, 0)), 4, (1, 0, 0, 0))

    objects = list(_get(scene, 'objects', ()))
    geometry = []
    materials = {}
    object_scales = []
    visible_positions = []
    visible_dimensions = []
    vertex_count = 0
    polygon_count = 0
    light_parameters = {}
    for obj in objects:
        data = _get(obj, 'data')
        obj_type = _get(obj, 'type', '')
        vertices = _get(data, 'vertices', ())
        polygons = _get(data, 'polygons', ())
        splines = _get(data, 'splines', ())
        modifiers = [(str(_get(mod, 'type', '')), bool(_get(mod, 'show_render', True))) for mod in _get(obj, 'modifiers', ())]
        geometry.append((_get(obj, 'name', ''), obj_type, _get(data, 'name', ''), len(vertices), len(polygons), len(splines), modifiers))
        if not _get(obj, 'hide_render', False):
            vertex_count += len(vertices)
            polygon_count += len(polygons)
            obj_matrix = _get(obj, 'matrix_world')
            if obj_type in {'MESH', 'CURVE', 'CURVES', 'SURFACE', 'META', 'FONT', 'VOLUME'}:
                visible_positions.append(_vector(_get(obj_matrix, 'translation', _get(obj, 'location', (0, 0, 0))), 3, (0, 0, 0)))
                visible_dimensions.append(_vector(_get(obj, 'dimensions', (0, 0, 0)), 3, (0, 0, 0)))
            if obj_type == 'LIGHT':
                light_key = _digest(_get(obj, 'name', ''))[:20]
                light_parameters[light_key] = dict(
                    _attributes(data, ('energy', 'size', 'size_y', 'shadow_soft_size', 'spread', 'angle')),
                    color=_numeric(_get(data, 'color', (1, 1, 1))))
                if _get(data, 'use_nodes', False):
                    materials['light:' + _get(data, 'name', '')] = data
        if obj_type in {'MESH', 'CURVE', 'CURVES', 'SURFACE', 'META', 'FONT', 'VOLUME'}:
            dimensions = _vector(_get(obj, 'dimensions', (0, 0, 0)), 3, (0, 0, 0))
            positive = [abs(value) for value in dimensions if value]
            if positive:
                object_scales.append(sorted(positive)[len(positive) // 2])
        for slot in _get(obj, 'material_slots', ()):
            material = _get(slot, 'material')
            if material is not None:
                materials[_get(material, 'name_full', _get(material, 'name', ''))] = material

    active_layers = []
    for layer in _get(scene, 'view_layers', ()):
        if not _get(layer, 'use', True):
            continue
        passes = _attributes(layer, (
            'use_pass_combined', 'use_pass_z', 'use_pass_normal', 'use_pass_uv',
            'use_pass_position', 'use_pass_vector', 'use_pass_mist',
            'use_pass_object_index', 'use_pass_material_index',
            'use_pass_diffuse_color', 'use_pass_glossy_color', 'use_pass_transmission_color',
            'use_pass_emit', 'use_pass_environment', 'use_pass_ambient_occlusion',
            'use_pass_cryptomatte_object', 'use_pass_cryptomatte_material', 'use_pass_cryptomatte_asset',
        ) + NONLINEAR_PASSES)
        passes.update(_attributes(_get(layer, 'cycles'), ('use_pass_volume_direct', 'use_pass_volume_indirect', 'use_pass_shadow_catcher', 'use_denoising', 'pass_debug_sample_count')))
        active_layers.append((_get(layer, 'name', ''), passes, [(_get(aov, 'name', ''), _get(aov, 'type', '')) for aov in _get(layer, 'aovs', ())]))

    settings = {
        'version_family': list(_version()[:2]),
        'render': _attributes(render, ('engine', 'film_transparent', 'use_motion_blur', 'motion_blur_shutter', 'use_multiview', 'use_border', 'use_compositing', 'use_sequencer')),
        'resolution': [width, height, _number(_get(render, 'pixel_aspect_x', 1)), _number(_get(render, 'pixel_aspect_y', 1))],
        'cycles': _attributes(cycles, (
            'max_bounces', 'diffuse_bounces', 'glossy_bounces', 'transmission_bounces',
            'volume_bounces', 'transparent_max_bounces', 'min_light_bounces', 'min_transparent_bounces',
            'caustics_reflective', 'caustics_refractive', 'sample_clamp_direct', 'sample_clamp_indirect',
            'blur_glossy', 'use_light_tree', 'use_adaptive_sampling', 'adaptive_threshold',
            'adaptive_min_samples', 'time_limit', 'use_guiding', 'shading_system', 'use_layer_samples',
            'sampling_pattern', 'volume_step_rate', 'volume_max_steps', 'dicing_rate',
        )),
        'denoise': denoise_settings(scene),
        'layers': active_layers,
        'camera': _attributes(camera_data, ('type', 'panorama_type')),
        'output': _attributes(_get(render, 'image_settings'), ('file_format', 'color_mode', 'color_depth', 'exr_codec', 'compression', 'quality')),
    }
    world = _get(scene, 'world')
    shader_owners = [materials[name] for name in sorted(materials)]
    if world is not None:
        shader_owners.append(world)
    material_key, material_parameters, parameter_count, sampled_count = _material_features(shader_owners)
    scene_scale = max(1.0, sorted(object_scales)[len(object_scales) // 2]) if object_scales else 1.0
    bounds = []
    median_dimensions = []
    for axis in range(3):
        values = sorted(position[axis] for position in visible_positions)
        bounds.append(_number(values[math.ceil((len(values) - 1) * .9)] - values[int((len(values) - 1) * .1)]) if values else 0.0)
        sizes = sorted(abs(dimensions[axis]) for dimensions in visible_dimensions)
        median_dimensions.append(sizes[len(sizes) // 2] if sizes else 0.0)
    dof = _get(camera_data, 'dof')
    focus_distance = _number(_get(dof, 'focus_distance', 0))
    focus_object = _get(dof, 'focus_object')
    if focus_object is not None:
        focus_position = _vector(_get(_get(focus_object, 'matrix_world'), 'translation', (0, 0, 0)), 3, (0, 0, 0))
        focus_distance = _number(math.sqrt(sum((a-b) ** 2 for a, b in zip(position, focus_position))))
    features = {
        'camera_position': position,
        'camera_rotation': rotation,
        'camera_fov': _number(_get(camera_data, 'angle', 0)),
        'camera_ortho_scale': _number(_get(camera_data, 'ortho_scale', 0)),
        'scene_scale': _number(scene_scale, 1.0),
        'object_count': sum(not _get(obj, 'hide_render', False) for obj in objects),
        'light_count': sum(_get(obj, 'type') == 'LIGHT' and not _get(obj, 'hide_render', False) for obj in objects),
        'geometry_key': _digest(sorted(geometry)),
        'material_key': material_key,
        'material_parameters': material_parameters,
        'material_parameter_count': parameter_count,
        'material_parameter_sampled': sampled_count,
        'light_parameters': dict(sorted(light_parameters.items())[:128]),
        'geometry_summary': {'visible_vertices': vertex_count, 'visible_polygons': polygon_count,
                             'visible_geometry_objects': len(visible_positions), 'bounds_extent': bounds,
                             'median_dimensions': median_dimensions},
        'camera_dof': {'enabled': float(bool(_get(dof, 'use_dof', False))),
                       'focus_distance': focus_distance if _get(dof, 'use_dof', False) else 0.0,
                       'fstop': _number(_get(dof, 'aperture_fstop', 0)) if _get(dof, 'use_dof', False) else 0.0},
    }
    return {
        'scene_key': _digest([str(project_key), _get(scene, 'name', '')]),
        'settings_key': _digest(settings),
        'camera_key': _digest([_get(camera, 'name', ''), _get(camera_data, 'name', ''), _get(camera_data, 'type', '')]),
        'features': features,
        'frame': int(_get(scene, 'frame_current', 1)),
        'pixels': width * height,
    }
