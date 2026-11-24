## Settings for gate priority painting

from bpy.props import EnumProperty, IntProperty
from bpy.types import PropertyGroup

from . import utils


def _switch_painted_group(self, context):
    """
    If the user flips Prefer/Avoid while already in Weight Paint mode,
    switch the active vertex group so the next stroke goes on the right map.
    """
    obj = context.active_object
    if obj is None or obj.type != "MESH" or obj.mode != "WEIGHT_PAINT":
        return
    vg = utils.ensure_vertex_group(obj, utils.MODE_GROUPS[self.paint_mode])
    obj.vertex_groups.active_index = vg.index


class PriorityBrushProperties(PropertyGroup):
    paint_mode: EnumProperty(
        name="Paint mode",
        description="Which map the brush paints",
        items=(
            (
                "PRIORITY",
                "Prefer",
                "Paint areas where gates should go",
                "ADD",
                0,
            ),
            (
                "AVOID",
                "Avoid",
                (
                    "Paint areas gates must stay off (faces, detailed show surfaces). "
                    "Overrides Prefer where both are painted"
                ),
                "CANCEL",
                1,
            ),
        ),
        default="PRIORITY",
        update=_switch_painted_group,
    )
    last_priority_painted: IntProperty(
        default=0,
        description="Number of vertices with a painted priority weight > 0, updated when painting finishes",
    )
    last_avoid_painted: IntProperty(
        default=0,
        description="Number of vertices painted as avoid, updated when painting finishes",
    )
