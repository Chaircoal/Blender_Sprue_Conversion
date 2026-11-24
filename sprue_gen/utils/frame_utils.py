#  FRAME
# Step 5 of the build: the rectangular runner frame around every part.

import bmesh
import bpy
from mathutils import Matrix, Vector

from ... import mesh_utils
from .layout_utils import Bounds
from .runners_utils import RUNNER_SEGMENTS, add_round_bar


def add_ball(bm, centre, radius, segments=RUNNER_SEGMENTS):
    """Add a sphere to bm. Used to round off the corners of the frame."""
    bmesh.ops.create_uvsphere(
        bm,
        u_segments=segments,
        v_segments=max(segments // 2, 3),
        radius=radius,
        matrix=Matrix.Translation(centre),
    )


def frame_bounds(placed_bounds, config):
    """
    Work out where the outer frame goes, around every placed part.

    Returns (inner, outer) Bounds: inner is the inside edge of the frame bars,
    outer is their centre lines (where runners overlap the bars to join them).
    """
    # Start with the injection cylinder so the frame always surrounds it,
    # even if a quadrant is empty
    x_min = -config.injection_diameter / 2
    x_max = config.injection_diameter / 2
    y_min = -config.injection_diameter / 2
    y_max = config.injection_diameter / 2

    # Grow the bounds to include every part
    for part_x_min, part_x_max, part_y_min, part_y_max in placed_bounds:
        x_min = min(x_min, part_x_min)
        x_max = max(x_max, part_x_max)
        y_min = min(y_min, part_y_min)
        y_max = max(y_max, part_y_max)

    # Push the bounds outward so the frame sits clear of the parts and gates
    inner = Bounds(
        x_min - config.frame_padding,
        x_max + config.frame_padding,
        y_min - config.frame_padding,
        y_max + config.frame_padding,
    )

    # Runners overlap the frame bars by half their width so they join them
    radius = config.frame_diameter / 2
    outer = Bounds(
        inner.x_min - radius,
        inner.x_max + radius,
        inner.y_min - radius,
        inner.y_max + radius,
    )
    return inner, outer


def add_frame(collection, outer, config, segments=RUNNER_SEGMENTS):
    """
    Build the rectangular runner frame as one manifold mesh (four round bars
    with a ball at each corner, unioned together) and link it into collection.

    outer (Bounds) is where the bar centre lines go, from frame_bounds.
    The frame is centred at Z=0. Returns the new object.
    """
    radius = config.frame_diameter / 2.0
    corners = [
        Vector((outer.x_min, outer.y_min, 0.0)),
        Vector((outer.x_max, outer.y_min, 0.0)),
        Vector((outer.x_max, outer.y_max, 0.0)),
        Vector((outer.x_min, outer.y_max, 0.0)),
    ]

    # Every piece in its own bmesh -> object
    pieces = []
    for i in range(4):
        bm_bar = bmesh.new()
        add_round_bar(bm_bar, corners[i], corners[(i + 1) % 4], radius, segments)
        pieces.append(mesh_utils.bmesh_to_object(f"_bar{i}", bm_bar))

        bm_ball = bmesh.new()
        add_ball(bm_ball, corners[i], radius, segments)
        pieces.append(mesh_utils.bmesh_to_object(f"_ball{i}", bm_ball))

    # Union the rest into the first bar, which becomes the frame
    frame_obj = pieces.pop(0)
    mesh_utils.merge_objects(frame_obj, pieces, solver="MANIFOLD")
    for obj in pieces:
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)

    bm = bmesh.new()
    bm.from_mesh(frame_obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(frame_obj.data)
    bm.free()
    frame_obj.data.update()

    frame_obj.name = "Sprue_Frame"
    frame_obj.data.name = "Sprue_Frame_Mesh"
    # bmesh_to_object linked it to the scene collection
    for owner in list(frame_obj.users_collection):
        owner.objects.unlink(frame_obj)
    collection.objects.link(frame_obj)
    return frame_obj
