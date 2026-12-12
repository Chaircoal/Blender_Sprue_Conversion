import bpy

from . import operators, properties, ui

if "bpy" in locals():
    import importlib

    importlib.reload(properties)
    importlib.reload(operators)
    importlib.reload(ui)


CLASSES = (
    properties.MeshSegmentProperties,
    properties.RelaxBoundaryProperties,
    operators.SPRUE_OT_PreprocessMesh,
    operators.SPRUE_OT_DrawForeground,
    operators.SPRUE_OT_GenerateBoundaries,
    operators.SPRUE_OT_SegmentMesh,
    operators.SPRUE_OT_RelaxBoundary,
    ui.SPRUE_PT_MeshSegment,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)

    bpy.types.Scene.meshsegment_properties = bpy.props.PointerProperty(
        type=properties.MeshSegmentProperties
    )
    bpy.types.Scene.relaxboundary_properties = bpy.props.PointerProperty(
        type=properties.RelaxBoundaryProperties
    )


def unregister():
    if hasattr(bpy.types.Scene, "relaxboundary_properties"):
        del bpy.types.Scene.relaxboundary_properties
    if hasattr(bpy.types.Scene, "meshsegment_properties"):
        del bpy.types.Scene.meshsegment_properties

    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
