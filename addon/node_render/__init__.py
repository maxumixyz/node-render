# SPDX-License-Identifier: GPL-3.0-or-later

bl_info = {
    "name": "Node Render",
    "author": "Maxümi",
    "version": (0, 4, 5),
    "blender": (4, 4, 0),
    "location": "Properties > Render > Node Render",
    "description": "Learning-based single-frame and animation rendering with Flamenco",
    "category": "Render",
}


def register():
    from . import ui

    ui.register()


def unregister():
    from . import ui

    ui.unregister()
