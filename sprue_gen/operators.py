import bpy
from mathutils import Vector

from ..priority_brush.utils import get_avoid_faces
from ..progress_bar import ProgressBarMixin
from .utils import frame_utils, gates_utils, layout_utils, merge_utils, runners_utils
from .utils.common_utils import BuildConfig, BuildReport


class SPRUE_OT_BuildSprue(ProgressBarMixin, bpy.types.Operator):
    """Build the sprue to connect parts together"""

    bl_idname = "sprue.build_sprue"
    bl_label = "Build Sprue"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        has_meshes = any(
            layout_utils.is_usable_part(o, context.view_layer)
            for o in context.view_layer.objects
        )
        return context.mode == "OBJECT" and has_meshes

    def steps(self, context):
        config = BuildConfig.from_settings(context.scene.spruegen_properties)
        report = BuildReport()

        # 1. Every part, largest first, and the central injection sprue
        yield 0.0, "Measuring parts"
        parts = layout_utils.get_all_part_volume()
        injection_obj = gates_utils.add_gate_cylinder(
            Vector((0, 0, 0)),
            Vector((0, 0, config.sprue_height)),
            config.injection_diameter,
            "Main_Injection_Sprue",
        )

        # 2. Lay every part out in its quadrant and gate it
        # (known largest working area is 240x180mm)
        placed_bounds = []  # world-space Bounds of every placed part
        gate_objects = []
        feeder_jobs = []  # (gate_base, side_y, extend_dir_x) for every gate
        quadrants = layout_utils.distribute_parts_to_quadrants(parts)
        for quad_num, quad_parts in quadrants.items():
            layout = layout_utils.QuadrantLayout(
                layout_utils.QUAD_SIGNS[quad_num], config
            )

            for part_obj, volume in quad_parts:
                # placed_bounds gains one entry per finished part
                yield (
                    0.05 + 0.65 * len(placed_bounds) / len(parts),
                    f"Placing and gating {part_obj.name}",
                )

                # Faces painted "avoid". Indices survive orient_part baking the
                # rotation in, so this set is good for the whole build
                avoid_faces = get_avoid_faces(part_obj)
                placed = layout.add_part(context, part_obj, avoid_faces)
                part_gates = gates_utils.add_part_gates(
                    placed, volume, avoid_faces, config
                )

                report.add_part(placed)
                report.add_gates(part_obj.name, part_gates)
                placed_bounds.append(placed.bounds)
                gate_objects += part_gates.objects
                feeder_jobs += part_gates.feeder_jobs

        # 3. The outer frame, then the runners inside it
        yield 0.7, "Building frame and runners"
        inner, outer = frame_utils.frame_bounds(placed_bounds, config)
        frame_obj = frame_utils.add_frame(outer, config)

        runner_objects = runners_utils.add_trunks(outer, config)
        link_objects, feeders_needed = runners_utils.add_gate_links(
            feeder_jobs, inner, placed_bounds, config
        )
        runner_objects += link_objects
        runner_objects += runners_utils.add_feeders(
            feeders_needed, outer, placed_bounds, config
        )

        for obj in [frame_obj, injection_obj] + runner_objects + gate_objects:
            context.collection.objects.link(obj)

        yield 0.8, "Merging into one mesh"
        merge_utils.merge_sprue(
            frame_obj, runner_objects + gate_objects + [injection_obj]
        )
        settings = context.scene.spruegen_properties
        settings.sprue_frame = frame_obj
        settings.built_parts.clear()
        for part_obj, _volume in parts:
            settings.built_parts.add().obj = part_obj

        for level, message in report.messages(
            len(gate_objects), len(runner_objects), len(link_objects), len(parts)
        ):
            self.report({level}, message)
        return {"FINISHED"}


class SPRUE_OT_MergeSprue(ProgressBarMixin, bpy.types.Operator):
    """Merge the built sprue and its parts into one mesh"""

    bl_idname = "sprue.merge_sprue"
    bl_label = "Merge Sprue"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        settings = context.scene.spruegen_properties
        frame_obj = settings.sprue_frame
        return (
            context.mode == "OBJECT"
            and frame_obj is not None
            and context.scene in frame_obj.users_scene
            and len(settings.built_parts) > 0
        )

    def steps(self, context):
        yield 0.0, "Merging into one mesh"
        settings = context.scene.spruegen_properties
        parts = [
            item.obj
            for item in settings.built_parts
            if item.obj is not None and context.scene in item.obj.users_scene
        ]
        part_copies = merge_utils.copy_parts(parts)
        for obj in part_copies:
            context.collection.objects.link(obj)
        merge_utils.merge_sprue(settings.sprue_frame, part_copies)
        merge_utils.hide_original_parts(parts)
        settings.built_parts.clear()
        return {"FINISHED"}
