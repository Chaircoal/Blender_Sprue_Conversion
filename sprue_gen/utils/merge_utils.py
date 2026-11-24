#  MERGING THE SPRUE
# The last step: copy the parts, boolean-union every piece into the frame, and
# hide the original parts so Clear all can bring them back later.

import bmesh
import bpy

# Called as mesh_utils.merge_objects (not imported by name) so tests can spy on it
from ... import mesh_utils


def copy_parts(collection, parts):
    """
    Copy every part so the originals can be restored later by Clear all.
    The copies are what gets joined into the sprue.
    parts is [(object, volume), ...]. Returns the copies.
    """
    part_copies = []
    for part_obj, _volume in parts:
        copy_obj = part_obj.copy()
        copy_obj.data = part_obj.data.copy()  # own mesh, so the original is untouched
        copy_obj.vertex_groups.clear()  # paint data stays on the original, not in the final sprue
        copy_obj.name = f"_part_copy_{part_obj.name}"
        collection.objects.link(copy_obj)
        part_copies.append(copy_obj)
    return part_copies


def merge_sprue(frame_obj, to_join):
    """
    Union every object in to_join into frame_obj, making the sprue a single,
    manifold, triangulated mesh. The objects in to_join are deleted.
    Returns the merged object.
    """
    merged = mesh_utils.merge_objects(frame_obj, to_join, solver="EXACT")

    for obj in to_join:
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)

    # Triangulate the merged mesh
    bm = bmesh.new()
    bm.from_mesh(merged.data)

    bmesh.ops.triangulate(
        bm,
        faces=bm.faces[:],
        quad_method="BEAUTY",
        ngon_method="BEAUTY",
    )
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    bm.to_mesh(merged.data)
    bm.free()
    merged.data.update()
    return merged


def hide_original_parts(parts):
    """
    Hide the original parts (the sprue now contains copies of them).
    Clear all looks for this marker to bring them back.
    """
    for part_obj, _volume in parts:
        part_obj["_sprue_hidden_by_build"] = True
        part_obj.hide_set(True)
