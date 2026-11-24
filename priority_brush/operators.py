import bpy
from bpy.props import EnumProperty

from . import utils


class SPRUE_OT_StartPriorityPaint(bpy.types.Operator):
    """Create the vertex group for the chosen paint mode (if needed) and enter Weight Paint mode to brush it on"""

    bl_idname = "sprue.start_priority_paint"
    bl_label = "Paint Gate Priority"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH" and obj.mode == "OBJECT"

    def execute(self, context):
        obj = context.active_object
        settings = context.scene.prioritybrush_properties

        # Make both groups up front so flipping Prefer/Avoid mid-session just
        # switches the active group
        for name in utils.MODE_GROUPS.values():
            utils.ensure_vertex_group(obj, name)
        vg = obj.vertex_groups[utils.MODE_GROUPS[settings.paint_mode]]
        obj.vertex_groups.active_index = vg.index

        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")

        # Sensible brush defaults so the first stroke behaves predictably:
        # full-strength brush, painting toward 1.0.
        # NOTE: as of Blender 5.0, unified_paint_settings lives on the
        # mode-specific Paint struct (tool_settings.weight_paint), not on
        # ToolSettings directly.
        tool_settings = context.scene.tool_settings
        wp = tool_settings.weight_paint
        if wp:
            ups = wp.unified_paint_settings
            ups.use_unified_strength = True
            ups.strength = 1.0
            if wp.brush:
                wp.brush.blend = "MIX"
                wp.brush.strength = 1.0
        tool_settings.vertex_group_weight = 1.0  # value new strokes paint with

        if settings.paint_mode == "AVOID":
            message = (
                "Weight Paint mode (Avoid): brush over areas gates must stay off, "
                "like faces or detailed show surfaces. Red = avoid. "
                "Hold Ctrl to erase."
            )
        else:
            message = (
                "Weight Paint mode (Prefer): brush on gate-priority areas. "
                "Red = high priority, Blue = low. Lower the 'Weight' value in the "
                "tool header (or hold Ctrl to erase) to paint lower-priority areas."
            )
        self.report({"INFO"}, message)
        return {"FINISHED"}


class SPRUE_OT_FinishPriorityPaint(bpy.types.Operator):
    """Leave Weight Paint mode and store the painted priority values"""

    bl_idname = "sprue.finish_priority_paint"
    bl_label = "Finish Painting"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH" and obj.mode == "WEIGHT_PAINT"

    def execute(self, context):
        obj = context.active_object
        settings = context.scene.prioritybrush_properties

        bpy.ops.object.mode_set(mode="OBJECT")

        values = utils.get_priority_values(obj)
        obj["_sprue_priority"] = values
        avoid_values = utils.get_avoid_values(obj)

        painted = utils.count_painted(values)
        avoided = utils.count_painted(avoid_values, utils.AVOID_MIN_WEIGHT)
        settings.last_priority_painted = painted
        settings.last_avoid_painted = avoided

        self.report(
            {"INFO"},
            f"Paint saved — {painted} of {len(obj.data.vertices)} vertex(es) "
            f"have priority > 0, {avoided} marked avoid.",
        )
        return {"FINISHED"}


class SPRUE_OT_ClearPriorityPaint(bpy.types.Operator):
    """Remove the painted gate-priority or avoid map"""

    bl_idname = "sprue.clear_priority_paint"
    bl_label = "Clear Paint Map"
    bl_options = {"REGISTER", "UNDO"}

    target: EnumProperty(
        name="Map",
        items=(
            ("PRIORITY", "Prefer", "Clear the gate-priority map"),
            ("AVOID", "Avoid", "Clear the avoid map"),
        ),
        default="PRIORITY",
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH" and obj.mode == "OBJECT"

    def execute(self, context):
        obj = context.active_object
        settings = context.scene.prioritybrush_properties

        vg = obj.vertex_groups.get(utils.MODE_GROUPS[self.target])
        if vg is not None:
            obj.vertex_groups.remove(vg)

        if self.target == "AVOID":
            settings.last_avoid_painted = 0
            self.report({"INFO"}, "Avoid map cleared.")
        else:
            if "_sprue_priority" in obj:
                del obj["_sprue_priority"]
            settings.last_priority_painted = 0
            self.report({"INFO"}, "Priority map cleared.")
        return {"FINISHED"}
