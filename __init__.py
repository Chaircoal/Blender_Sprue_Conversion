## This is the main file that blender runs
## contains the methods to register and unregister the other classes and files

# Description for users before downloading the addon

# Handles reloading within Blender
# Enables the use of the "Reload Scripts" button
from . import (
    dfm,
    mesh_segment,
    mesh_utils,
    overview,
    priority_brush,
    sprue_gen,
)

if "bpy" in locals():
    import importlib

    importlib.reload(mesh_utils)

    importlib.reload(overview)
    importlib.reload(mesh_segment)
    importlib.reload(dfm)
    importlib.reload(priority_brush)
    importlib.reload(sprue_gen)

import bpy

#  REGISTRATION

MODULES = [overview, mesh_segment, dfm, priority_brush, sprue_gen]


def register():
    for module in MODULES:
        module.register()


def unregister():
    for module in reversed(MODULES):
        module.unregister()


if __name__ == "__main__":
    register()
