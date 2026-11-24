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
