import bpy

from . import operators


class SPRUE_PT_MeshSegment(bpy.types.Panel):
    bl_label = "Mesh Segment Tools"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Sprue Tool"
    bl_order = 3

    def draw(self, context):
        layout: bpy.types.UILayout = self.layout
        col = layout.column(align=True)
        props = context.scene.meshsegment_properties

        # --- Preprocess & Draw Foreground ---
        col.operator(operators.SPRUE_OT_PreprocessMesh.bl_idname, icon="GRID")
        col.operator(operators.SPRUE_OT_DrawForeground.bl_idname, icon="BRUSH_DATA")

        # --- Generate Segments ---
        row = col.row(align=True)
        row.operator(operators.SPRUE_OT_GenerateSegments.bl_idname, icon="VERTEXSEL")
        if props.meshsegment_settings:
            row.prop(props, "meshsegment_settings", text="", icon="DOWNARROW_HLT")
        else:
            row.prop(props, "meshsegment_settings", text="", icon="RIGHTARROW")
        if props.meshsegment_settings:
            col.separator()
            box = col.box()
            box.label(text="Generate Segments Settings")
            box.prop(props, "lambda_weight")
            box.prop(props, "beta")
            col.separator()

        # --- Relax Boundary ---
        relax_props = context.scene.relaxboundary_properties
        row = col.row(align=True)
        row.operator(operators.SPRUE_OT_RelaxBoundary.bl_idname)
        if relax_props.relax_settings:
            row.prop(relax_props, "relax_settings", text="", icon="DOWNARROW_HLT")
        else:
            row.prop(relax_props, "relax_settings", text="", icon="RIGHTARROW")
        if relax_props.relax_settings:
            col.separator()
            box = col.box()
            box.label(text="Relax Boundary Settings")
            box.prop(relax_props, "iterations")
            box.prop(relax_props, "interpolation")
            box.prop(relax_props, "even_spacing")
            col.separator()

        # --- Segment Mesh ---
        col.operator(operators.SPRUE_OT_SegmentMesh.bl_idname, icon="MOD_BOOLEAN")
