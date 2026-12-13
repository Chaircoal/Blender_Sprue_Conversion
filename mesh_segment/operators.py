## Operators used to segment the meshes

import traceback

import bmesh
import bpy
import numpy as np
from bmesh.types import BMEdgeSeq

from ..progress_bar import ProgressBarMixin
from . import exceptions, utils


class SPRUE_OT_PreprocessMesh(ProgressBarMixin, bpy.types.Operator):
    """Prepare selected mesh for slicing."""

    bl_idname = "sprue.preprocess_mesh"
    bl_label = "Preprocess Mesh"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context) -> bool:
        obj = context.active_object
        return obj is not None and obj.type == "MESH"

    def steps(self, context):
        obj = context.active_object

        yield 0.0, "Computing shape diameter (SDF)"
        try:
            obj["_sdf"] = utils.get_sdf(obj.data)
        except exceptions.MeshSegmentError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        except Exception as e:
            traceback.print_exc()
            self.report({"ERROR"}, f"{type(e).__name__}: {e!s}")
            return {"CANCELLED"}

        self.report({"INFO"}, f"Calculated SDF for {len(obj['_sdf'])} vertices.")

        return {"FINISHED"}


class SPRUE_OT_DrawForeground(bpy.types.Operator):
    """Select vertices of the part you want to extract from the mesh."""

    bl_idname = "sprue.draw_foreground"
    bl_label = "Select Part to Extract"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context) -> bool:
        obj = context.active_object
        return obj is not None and obj.type == "MESH"

    def execute(self, context) -> set[str]:
        bpy.ops.object.mode_set(mode="EDIT")
        return {"FINISHED"}


class SPRUE_OT_GenerateSegments(ProgressBarMixin, bpy.types.Operator):
    """Assigns materials to segments based on the selected seed vertices."""

    bl_idname = "sprue.generate_segments"
    bl_label = "Generate Segments"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context) -> bool:
        obj = context.active_object
        return obj is not None and obj.type == "MESH"

    def steps(self, context):
        obj = context.active_object

        try:
            mesh = obj.data
            if obj.get("_sdf") is None:
                yield 0.0, "Computing shape diameter (SDF)"
                obj["_sdf"] = utils.get_sdf(mesh)

            sdf_array = np.asarray(obj["_sdf"])
            lambda_weight = context.scene.meshsegment_properties.lambda_weight
            beta = context.scene.meshsegment_properties.beta

            bpy.ops.object.mode_set(mode="OBJECT")  # ensure vertex selection updated

            yield 0.5, "Labelling vertices"
            vertex_labels = utils.get_vertex_labels(
                mesh, sdf_array, lambda_weight, beta
            )

            # Preview with the colours the pieces will get when segmented
            yield 0.9, "Colouring segments"
            current = obj.get("_sprue_colour", 0)
            mat_fg = utils.get_colour_material(
                utils.next_colour_index(context.scene, current)
            )
            mat_bg = utils.get_colour_material(current)

            utils.assign_segment_materials(mesh, vertex_labels, mat_fg, mat_bg)
        except exceptions.MeshSegmentError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        except Exception as e:
            traceback.print_exc()
            self.report({"ERROR"}, f"{type(e).__name__}: {e!s}")
            return {"CANCELLED"}
        return {"FINISHED"}


class SPRUE_OT_RelaxBoundary(ProgressBarMixin, bpy.types.Operator):
    bl_idname = "sprue.relax_boundary"
    bl_label = "Relax Boundary"
    bl_description = "Relax boundary loops between segments, so they are smoother"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "MESH"

    def steps(self, context):
        obj = context.active_object
        mesh = obj.data
        original_mode = obj.mode

        # refresh mesh data
        if original_mode == "EDIT":
            bpy.ops.object.mode_set(mode="OBJECT")

        # early exit if no boundary between materials
        mats = np.empty(len(mesh.polygons), dtype=np.int32)
        mesh.polygons.foreach_get("material_index", mats)
        if mats.size == 0 or mats.min() == mats.max():
            bpy.ops.object.mode_set(mode=original_mode)
            self.report({"WARNING"}, "There's no boundary loop to relax.")
            return {"CANCELLED"}

        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")

        bm_mod = bmesh.from_edit_mesh(mesh)

        boundary_edges: list[BMEdgeSeq] = []
        yield 0.1, "Finding boundary"
        for e in bm_mod.edges:
            faces = e.link_faces
            # select edges between faces with different materials
            if len(faces) >= 2:
                first_mat = faces[0].material_index
                if any(f.material_index != first_mat for f in faces[1:]):
                    boundary_edges.append(e)
                    e.select_set(True)

        if not boundary_edges:
            bpy.ops.object.mode_set(mode=original_mode)
            self.report({"WARNING"}, "There's no boundary loop to relax.")
            return {"CANCELLED"}

        bm_mod.select_flush(False)

        yield 0.5, "Relaxing boundary"
        props = context.scene.relaxboundary_properties

        bmesh.ops.relax_edge_loops(
            bm_mod,
            geom=boundary_edges,
            interpolation=props.interpolation,
            iterations=props.iterations,
            even_spacing=props.even_spacing,
        )

        yield 0.9, "Updating mesh"
        bm_mod.normal_update()
        bmesh.update_edit_mesh(mesh, loop_triangles=True, destructive=False)

        # don't return to original mode to show relaxed loop selected in edit mode
        return {"FINISHED"}


class SPRUE_OT_SegmentMesh(ProgressBarMixin, bpy.types.Operator):
    """Segments the mesh, by material, into separate objects."""

    bl_idname = "sprue.segment_mesh"
    bl_label = "Segment Mesh"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context) -> bool:
        obj = context.active_object
        return obj is not None and obj.type == "MESH"

    def steps(self, context: bpy.types.Context):
        obj = context.active_object

        if len(obj.material_slots) < 2:
            self.report({"ERROR"}, "Object must have 2 or more materials to separate.")
            return {"CANCELLED"}

        original_mode = obj.mode
        if original_mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")

        # clear sdf for future segmentations
        if "_sdf" in obj:
            del obj["_sdf"]

        remainder_colour = obj.get("_sprue_colour", 0)
        remainder_mat = utils.get_colour_material(remainder_colour)
        pre_segment_objs = set(bpy.context.scene.objects)

        yield 0.0, "Separating by material"
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.separate(type="MATERIAL")
        bpy.ops.object.mode_set(mode="OBJECT")

        post_segment_objs = set(bpy.context.scene.objects)
        new_objs = list(post_segment_objs - pre_segment_objs)
        new_objs.append(obj)

        # The bg labelled obj keeps its colour, fg keeps its new one
        for i, o in enumerate(new_objs):
            yield 0.3 + 0.7 * i / len(new_objs), f"Filling {o.name}"
            if o.data.materials[0] == remainder_mat:
                o["_sprue_colour"] = remainder_colour
            else:
                o["_sprue_colour"] = utils.next_colour_index(
                    context.scene, remainder_colour
                )
            utils.fill_mesh(o.data, use_beauty=True)

        # Make the bg labelled piece the only selected and active object
        remainder = next(
            (o for o in new_objs if o["_sprue_colour"] == remainder_colour), obj
        )
        for o in new_objs:
            o.select_set(o is remainder)
        context.view_layer.objects.active = remainder

        if original_mode != "OBJECT":
            bpy.ops.object.mode_set(mode=original_mode)
        return {"FINISHED"}
