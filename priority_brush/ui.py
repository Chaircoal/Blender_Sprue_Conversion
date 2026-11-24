import bpy

from . import operators


class SPRUE_PT_PriorityBrush(bpy.types.Panel):
    bl_label = "Gate Priority (optional)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Sprue Tool"
    bl_order = 4

    def draw(self, context):
        layout: bpy.types.UILayout = self.layout
        props = context.scene.prioritybrush_properties
        avoiding = props.paint_mode == "AVOID"

        # Gate priority heatmap (Blender's native Weight Paint tool)
        box = layout.box()

        # Prefer / Avoid toggle (switching while painting swaps the active map)
        box.row().prop(props, "paint_mode", expand=True)

        if context.mode == "PAINT_WEIGHT":
            if avoiding:
                box.label(text="Painting AVOID | Red = no gates", icon="ERROR")
            else:
                box.label(text="Red = high priority | Blue = low", icon="INFO")
            row = box.row()
            row.scale_y = 1.4
            row.operator(
                operators.SPRUE_OT_FinishPriorityPaint.bl_idname,
                icon="CHECKMARK",
                text="Finish painting",
            )
        else:
            if avoiding:
                box.label(text="Brush areas gates must avoid", icon="INFO")
                paint_text = "Paint avoid areas"
            else:
                box.label(text="Brush areas that should get gates", icon="INFO")
                paint_text = "Paint gate priority"
            box.operator(
                operators.SPRUE_OT_StartPriorityPaint.bl_idname,
                icon="BRUSH_DATA",
                text=paint_text,
            )

            if props.last_priority_painted > 0:
                row = box.row()
                row.label(
                    text=f"{props.last_priority_painted} vertex(es) marked priority"
                )
                op = row.operator(
                    operators.SPRUE_OT_ClearPriorityPaint.bl_idname,
                    icon="TRASH",
                    text="",
                )
                op.target = "PRIORITY"

            if props.last_avoid_painted > 0:
                row = box.row()
                row.label(text=f"{props.last_avoid_painted} vertex(es) marked avoid")
                op = row.operator(
                    operators.SPRUE_OT_ClearPriorityPaint.bl_idname,
                    icon="TRASH",
                    text="",
                )
                op.target = "AVOID"
