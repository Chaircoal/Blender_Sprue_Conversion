import bpy

from . import operators, ui, utils

if "bpy" in locals():
    import importlib

    importlib.reload(utils)
    importlib.reload(operators)
    importlib.reload(ui)

CLASSES = (
    operators.SPRUE_OT_ClearAll,
    ui.SPRUE_PT_Main,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
