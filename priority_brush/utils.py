import bmesh
import numpy as np
from mathutils import Vector

#  GATE-PRIORITY PAINTING (weight paint based)
# Users brush values on with Blender's built-in Weight Paint tool.
# We just manage the vertex groups and read the weights back out.
#
# Two maps are kept, each in its own vertex group (weight paint can't store
# negative values, so "avoid" can't share a group with "prefer"):
#   PRIORITY_VG_NAME - where the user would like gates
#   AVOID_VG_NAME    - where gates should not go (faces, detailed show surfaces)
# Where both are painted, avoid wins.
PRIORITY_VG_NAME = "SpruePriority"
AVOID_VG_NAME = "SprueAvoid"

# A vertex counts as "avoid" once its painted weight is above this. Kept low so
# the soft falloff at the edge of a brush stroke still counts
AVOID_MIN_WEIGHT = 0.05

# paint_mode enum value -> vertex group it paints
MODE_GROUPS = {
    "PRIORITY": PRIORITY_VG_NAME,
    "AVOID": AVOID_VG_NAME,
}


def ensure_vertex_group(obj, name):
    """
    Get/create the vertex group called name.
    A freshly created group is zeroed on every vertex so the
    whole mesh shows blue/zero in Weight Paint mode
    until the user brushes it, rather than unweighted grey.
    """
    vg = obj.vertex_groups.get(name)
    if vg is None:
        vg = obj.vertex_groups.new(name=name)
        all_indices = list(range(len(obj.data.vertices)))
        vg.add(all_indices, 0.0, "REPLACE")
    return vg


def ensure_priority_vertex_group(obj):
    """Get/create the gate-priority vertex group."""
    return ensure_vertex_group(obj, PRIORITY_VG_NAME)


def get_group_values(obj, name):
    """
    Read the vertex group called name out as a plain list of floats,
    one entry per vertex (0.0 for any vertex not in the group).
    Returns [] if the mesh has no such group.
    """
    vg = obj.vertex_groups.get(name)
    if vg is None:
        return []

    values = [0.0] * len(obj.data.vertices)
    for v in obj.data.vertices:
        for g in v.groups:
            if g.group == vg.index:
                values[v.index] = g.weight
                break
    return values


def get_priority_values(obj):
    """Raw painted gate-priority weights (see get_group_values)."""
    return get_group_values(obj, PRIORITY_VG_NAME)


def get_avoid_values(obj):
    """Raw painted avoid weights (see get_group_values)."""
    return get_group_values(obj, AVOID_VG_NAME)


def get_effective_priority_values(obj):
    """
    Gate-priority weights with avoid applied: any vertex painted "avoid"
    reads as 0 priority. This is what gate placement should use.
    Returns [] if the mesh has no priority group.
    """
    priority = get_priority_values(obj)
    if not priority:
        return []

    avoid = get_avoid_values(obj)
    if not avoid:
        return priority

    return [
        0.0 if avoid[i] > AVOID_MIN_WEIGHT else weight
        for i, weight in enumerate(priority)
    ]


def get_avoid_faces(obj):
    """
    Indices of every face that touches an avoid-painted vertex, as a frozenset.
    A face counts if any one of its corners is painted, so a gate can't
    land on the edge of an avoid area. Empty if nothing is painted.
    """
    avoid = get_avoid_values(obj)
    if not avoid:
        return frozenset()

    avoid_verts = {i for i, weight in enumerate(avoid) if weight > AVOID_MIN_WEIGHT}
    if not avoid_verts:
        return frozenset()

    return frozenset(
        poly.index
        for poly in obj.data.polygons
        if any(v in avoid_verts for v in poly.vertices)
    )


def count_painted(values, threshold=0.001):
    """How many vertices in values are painted above threshold."""
    return sum(1 for v in values if v > threshold)


#  READING PAINT FOR GATE PLACEMENT
# Used by sprue_gen to find where the user wants gates. Faces painted "avoid"
# are always left out: avoid beats priority.


def get_weighted_vertices_local(obj, min_weight=0.02):
    """
    Return [(local_position: Vector, weight: float), ...] for every vertex
    whose painted gate-priority weight exceeds min_weight. Local (mesh) space,
    independent of the object's current transform. Empty list if nothing painted.
    """
    weights = get_effective_priority_values(obj)
    if not weights:
        return []
    pts = []
    for v in obj.data.vertices:
        if v.index < len(weights):
            w = weights[v.index]
        else:
            w = 0.0

        if w > min_weight:
            pts.append((v.co.copy(), w))
    return pts


#  SPRUE FRAME GENERATION
def get_face_weights(obj, weights, min_weight, avoid_faces=frozenset()):
    """
    Average painted weight of every face that is painted above min_weight.
    Faces in avoid_faces (painted "avoid") are left out: avoid beats priority.
    Returns {face_index: average_weight}.
    """
    face_weights = {}
    for poly in obj.data.polygons:
        if poly.index in avoid_faces:
            continue
        vertex_weights = []
        for vertex_index in poly.vertices:
            if vertex_index < len(weights):
                vertex_weights.append(weights[vertex_index])

        if not vertex_weights:
            continue

        average = sum(vertex_weights) / len(vertex_weights)
        if average > min_weight:
            face_weights[poly.index] = average

    return face_weights


def get_painted_normal(obj, min_weight):
    """
    The direction the painted area faces, in the object's local space: the
    average of the painted faces' normals, weighted by paint strength and face area.
    Returns None if nothing is painted, or if the painted faces point so many
    different ways (for example paint on opposite sides of the part) that an
    average would be meaningless.
    """
    weights = get_effective_priority_values(obj)
    if not weights:
        return None

    face_weights = get_face_weights(obj, weights, min_weight)
    if not face_weights:
        return None

    total_normal = Vector((0.0, 0.0, 0.0))
    total_strength = 0.0
    for face_index, weight in face_weights.items():
        poly = obj.data.polygons[face_index]
        strength = weight * poly.area
        total_normal = total_normal + poly.normal * strength
        total_strength += strength

    if total_strength < 1e-9:
        return None

    # 1.0 means every painted face points the same way, near 0 means they cancel out
    agreement = total_normal.length / total_strength
    if agreement < 0.3:
        return None

    return total_normal.normalized()


def get_painted_faces(obj, min_weight, avoid_faces=frozenset()):
    """
    Every painted face of obj as (weight, face_centre_world, face_normal_world),
    strongest first, leaving out faces in avoid_faces. World space, so the part must already be placed and
    context.view_layer.update() called so obj.matrix_world is current.
    """
    weights = get_effective_priority_values(obj)
    if not weights:
        return []

    face_weights = get_face_weights(obj, weights, min_weight, avoid_faces)
    matrix = obj.matrix_world
    normal_matrix = matrix.to_3x3().inverted_safe().transposed()

    painted_faces = []
    for face_index, weight in face_weights.items():
        poly = obj.data.polygons[face_index]
        centre_world = matrix @ poly.center
        normal_world = (normal_matrix @ poly.normal).normalized()
        painted_faces.append((weight, centre_world, normal_world))

    painted_faces.sort(key=lambda face: face[0], reverse=True)
    return painted_faces


def find_painted_clusters(obj, min_weight=0.05, avoid_faces=frozenset()):
    """
    Group the painted faces (minus any in avoid_faces) into connected regions (a flood-fill over shared
    edges), so separate paint blobs on the same part stay separate.

    Returns a list of regions, strongest first. Each region is a list of
    (weight, face_centre_world, face_normal_world), strongest face first. The list is empty if
    nothing was painted above min_weight.
    World space, so the part must already be placed and
    context.view_layer.update() called so obj.matrix_world is current.
    """
    weights = get_effective_priority_values(obj)
    if not weights or max(weights, default=0.0) <= min_weight:
        return []

    face_weights = get_face_weights(obj, weights, min_weight, avoid_faces)
    if not face_weights:
        return []

    mesh = obj.data
    matrix = obj.matrix_world
    normal_matrix = matrix.to_3x3().inverted_safe().transposed()

    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.faces.ensure_lookup_table()

    qualifying = set(face_weights.keys())
    visited = set()
    clusters = []

    for start in qualifying:
        if start in visited:
            continue
        stack = [start]
        cluster = set()
        while stack:
            face_index = stack.pop()
            if face_index in visited or face_index not in qualifying:
                continue
            visited.add(face_index)
            cluster.add(face_index)
            for edge in bm.faces[face_index].edges:
                for linked in edge.link_faces:
                    if linked.index in qualifying and linked.index not in visited:
                        stack.append(linked.index)
        clusters.append(cluster)

    bm.free()

    regions = []
    for cluster in clusters:
        region = []
        for face_index in cluster:
            poly = mesh.polygons[face_index]
            centre_world = matrix @ poly.center
            normal_world = (normal_matrix @ poly.normal).normalized()
            region.append((face_weights[face_index], centre_world, normal_world))
        region.sort(key=lambda face: face[0], reverse=True)
        regions.append(region)

    # Region with the strongest paint first
    regions.sort(key=lambda region: region[0][0], reverse=True)
    return regions


def get_painted_face_normals(obj, min_weight, avoid_faces=frozenset()):
    """
    Normals (local space, as an (N, 3) array) of every painted face, and how
    much each one counts (paint weight times face area, as an (N,) array).
    """
    weights = get_effective_priority_values(obj)
    if not weights:
        return np.zeros((0, 3)), np.zeros(0)

    face_weights = get_face_weights(obj, weights, min_weight, avoid_faces)
    normals = []
    strengths = []
    for face_index, weight in face_weights.items():
        poly = obj.data.polygons[face_index]
        normals.append(poly.normal[:])
        strengths.append(weight * poly.area)

    if not normals:
        return np.zeros((0, 3)), np.zeros(0)
    return np.array(normals), np.array(strengths)
