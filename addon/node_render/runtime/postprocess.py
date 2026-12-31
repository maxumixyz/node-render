"""Run the original compositor once on a validated full-frame EXR."""

from pathlib import Path
import shutil

from image_io import save_result


def denoise_settings(scene):
    cycles = scene.cycles
    return {
        layer.name: {
            "enabled": bool(cycles.use_denoising and layer.cycles.use_denoising),
            "prefilter": cycles.denoising_prefilter,
            "quality": cycles.denoising_quality,
            "inputs": cycles.denoising_input_passes,
        }
        for layer in scene.view_layers if layer.use
    }


def composite(scene, linear_file, destination, settings):
    import bpy
    render = scene.render
    if render.image_settings.file_format == "OPEN_EXR_MULTILAYER":
        if render.image_settings.color_depth != "32" or render.image_settings.exr_codec != "ZIP":
            raise ValueError("This multilayer EXR encoding requires complete-frame rendering")
        if any(value["enabled"] for value in settings.values()):
            raise ValueError("Denoised multilayer EXR requires complete-frame rendering")
        if scene.use_nodes and render.use_compositing:
            raise ValueError("Composited multilayer EXR requires complete-frame rendering to retain its Composite pass")
        destination = Path(str(destination) + ".exr")
        shutil.copyfile(linear_file, destination)
        return destination
    had_compositor = bool(scene.use_nodes and render.use_compositing)
    scene.use_nodes = True
    render.use_compositing = True
    render.use_sequencer = False
    render.use_stamp = False
    tree = scene.node_tree
    if not had_compositor:
        tree.nodes.clear()
    old_nodes = [node for node in tree.nodes if node.type == "R_LAYERS"]
    image = bpy.data.images.load(str(linear_file), check_existing=False)
    providers = {}
    aliases = {"Image": ("Combined", "Image"), "Noisy Image": ("Combined", "Image"),
               "Depth": ("Depth", "Z"), "Env": ("Env", "Environment")}

    def provider(layer_name):
        if layer_name in providers:
            return providers[layer_name]
        node = tree.nodes.new("CompositorNodeImage")
        node.image = image
        node.layer = layer_name
        node.update()

        def socket(name):
            for candidate in aliases.get(name, (name,)):
                result = node.outputs.get(candidate)
                if result is not None:
                    return result
            raise ValueError("Missing merged EXR pass: " + layer_name + "." + name)

        beauty = socket("Image")
        parameters = settings[layer_name]
        if parameters["enabled"]:
            denoise = tree.nodes.new("CompositorNodeDenoise")
            denoise.use_hdr = True
            denoise.prefilter = parameters["prefilter"]
            denoise.quality = parameters["quality"]
            tree.links.new(beauty, denoise.inputs["Image"])
            if parameters["inputs"] in {"RGB_ALBEDO", "RGB_ALBEDO_NORMAL"}:
                tree.links.new(socket("Denoising Albedo"), denoise.inputs["Albedo"])
            if parameters["inputs"] == "RGB_ALBEDO_NORMAL":
                tree.links.new(socket("Denoising Normal"), denoise.inputs["Normal"])
            beauty = denoise.outputs["Image"]
        providers[layer_name] = (socket, beauty)
        return socket, beauty

    if had_compositor:
        for old in old_nodes:
            layer_name = old.layer or next(iter(settings))
            socket, beauty = provider(layer_name)
            for link in list(tree.links):
                if link.from_node == old:
                    source = beauty if link.from_socket.name == "Image" else socket(link.from_socket.name)
                    tree.links.new(source, link.to_socket)
            tree.nodes.remove(old)
        if not any(node.type == "COMPOSITE" and node.inputs[0].is_linked for node in tree.nodes):
            raise ValueError("The original compositor has no connected Composite output")
    else:
        output = tree.nodes.new("CompositorNodeComposite")
        tree.links.new(provider(next(iter(settings)))[1], output.inputs["Image"])
    render.use_file_extension = True
    render.use_overwrite = True
    render.use_placeholder = False
    destination = Path(str(destination) + render.file_extension)
    render.filepath = str(destination)
    if "FINISHED" not in bpy.ops.render.render(write_still=False):
        raise RuntimeError("Final compositor render was cancelled")
    save_result(scene, destination)
    return destination
