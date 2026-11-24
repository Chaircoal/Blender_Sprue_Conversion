#  LAYOUT: COLLECT, ORIENT AND PLACE THE PARTS
# Steps 1-3 of the build. Every visible part is collected (largest first) and
# dealt out to the four quadrants around the injection sprue. Each part is
# then laid flat with its painted gate area turned toward the injection point
# (orient_part), and placed in the next free spot of its quadrant's rows
# (QuadrantLayout).

import math
from dataclasses import dataclass
from typing import NamedTuple

import bmesh
import bpy
import numpy as np
from mathutils import Quaternion, Vector

from ... import mesh_utils
from ...priority_brush.utils import (
    get_painted_face_normals,
    get_painted_normal,
    get_weighted_vertices_local,
)
from .common_utils import GATE_MAX_FACING_ANGLE_DEG, debug


#  COLLECTING PARTS


# Objects this add-on creates itself. They must never be treated as parts,
# otherwise running the operator a second time would pick them up as parts
GENERATED_NAME_PREFIXES = (
    "Main_Injection_Sprue",
    "Sprue_Frame",
    "_gate_",
    "_runner_",
    "_part_copy_",
)


def is_usable_part(obj, view_layer=None):
    """
    True if obj is a mesh the user can currently see (not hidden, not disabled,
    not in an excluded or hidden collection) and was not built by this add-on.
    """
    if obj.type != "MESH":
        return False

    if obj.name.startswith(GENERATED_NAME_PREFIXES):
        return False

    return obj.visible_get(view_layer=view_layer)


def get_all_part_volume():
    """
    Get (object, volume) for every visible part in the scene, largest first.
    """
    parts_volume = []
    view_layer = bpy.context.view_layer

    for obj in view_layer.objects:
        if not is_usable_part(obj, view_layer):
            continue

        bm = bmesh.new()
        bm.from_mesh(obj.data)
        mesh_volume = bm.calc_volume()
        bm.free()

        # calc_volume ignores the object's scale, so apply it here
        scale_factor = abs(obj.scale.x * obj.scale.y * obj.scale.z)
        volume = mesh_volume * scale_factor

        parts_volume.append((obj, volume))

    # Largest first
    parts_volume.sort(key=lambda part: part[1], reverse=True)
    return parts_volume


def distribute_parts_to_quadrants(sorted_parts):
    """
    Get a list of parts in their respective quadrants. Using RR approach to place the biggest parts equally.
    """
    quadrants = {1: [], 2: [], 3: [], 4: []}
    current_quadrant = 1

    for part in sorted_parts:
        quadrants[current_quadrant].append(part)
        current_quadrant += 1
        if current_quadrant > 4:
            current_quadrant = 1

    return quadrants


# signs of each quadrant of the sprue
QUAD_SIGNS = {
    1: Vector((1.0, 1.0, 0.0)),
    2: Vector((-1.0, 1.0, 0.0)),
    3: Vector((-1.0, -1.0, 0.0)),
    4: Vector((1.0, -1.0, 0.0)),
}


#  ORIENTING A PART
# Work out where and which way the painted gate-priority area faces. orient_part
# lays the part flat first (find_thinnest_axis), then turns the painted faces
# toward the injection point (best_turn_toward). With nothing painted we look
# for the largest flat patch on the part's sides instead (find_flat_gate_region).


def fit_weighted_plane(points_weights):
    """
    Weighted least-squares plane fit through [(Vector, weight), ...] (needs >= 2 points).

    Returns a dict:
      'centroid'   - weighted centroid (Vector)
      'normal'     - best-fit plane normal (Vector), meaningful when not degenerate
      'line_direction'    - the direction the points mostly spread along
      'valid_normal_axes' - (Vector, Vector) at right angles to line_direction.
                            When the points are (near) collinear, any direction in
                            the circle these two span is a valid plane normal
      'degenerate' - True if the points are (near) collinear (a thin strip), so
                     'normal' is only one of many valid choices and the caller
                     has to pick one itself
    """
    pts = np.array([[p.x, p.y, p.z] for p, w in points_weights])
    wts = np.array([w for p, w in points_weights])
    wsum = wts.sum()
    centroid = (pts * wts[:, None]).sum(axis=0) / wsum

    diff = pts - centroid
    cov = (diff * wts[:, None]).T @ diff / wsum

    eigvals, eigvecs = np.linalg.eigh(cov)  # ascending order
    normal = Vector(eigvecs[:, 0]).normalized()
    axis_b = Vector(eigvecs[:, 1]).normalized()
    axis_c = Vector(eigvecs[:, 2]).normalized()

    spread = max(eigvals[2], 1e-9)
    degenerate = (eigvals[1] / spread) < 0.05

    return {
        "centroid": Vector(centroid),
        "normal": normal,
        "line_direction": axis_c,
        "valid_normal_axes": (normal, axis_b),
        "degenerate": degenerate,
    }


def face_area_normal_tensor(bm):
    """
    Area-weighted normal structure tensor M = sum(area_f * outer(n_f, n_f)) over
    every face of bm (local mesh space). The eigenvector of M with the LARGEST
    eigenvalue is the axis that, if made vertical, leaves the least surface area
    vertical (i.e. the object's flattest resting axis).
    """
    bm.faces.ensure_lookup_table()
    M = np.zeros((3, 3))
    for f in bm.faces:
        area = f.calc_area()
        if area <= 1e-9:
            continue
        n = f.normal.normalized()
        nv = np.array([n.x, n.y, n.z])
        M += area * np.outer(nv, nv)
    return M


def best_flat_axis(M):
    """Axis (Vector) minimising vertical surface area, given a structure tensor M."""
    eigvals, eigvecs = np.linalg.eigh(M)
    return Vector(eigvecs[:, -1]).normalized()


def best_axis_in_plane(M, axis_b, axis_c, samples=36):
    """
    Among the circle of unit vectors spanned by axis_b/axis_c (the directions a
    degenerate plane-fit's normal could validly be), pick the one minimising
    vertical surface area (maximising axis^T M axis).
    """
    best_axis, best_score = axis_b, None
    for i in range(samples):
        theta = math.pi * i / samples  # 0..180 deg; axis and -axis are equivalent here
        candidate = (axis_b * math.cos(theta) + axis_c * math.sin(theta)).normalized()
        cv = np.array([candidate.x, candidate.y, candidate.z])
        score = float(cv @ M @ cv)
        if best_score is None or score > best_score:
            best_score, best_axis = score, candidate
    return best_axis


def axis_for_line_shaped_paint(obj, M, fit, min_weight):
    """
    Paint that is a thin strip (or several strips in a row) doesn't define a
    plane: a gate could come from any direction around the strip. So instead of
    guessing, use the direction the painted faces really face, which puts the
    gate on the surface the user painted.

    A gate can't point along the strip, so that part of the direction is removed.
    If the painted faces don't agree on a direction, fall back to the direction
    (around the strip) that leaves the least vertical surface area.
    """
    line_direction = fit["line_direction"]
    normal_a, normal_b = fit["valid_normal_axes"]

    painted_normal = get_painted_normal(obj, min_weight)
    if painted_normal is not None:
        along_strip = painted_normal.dot(line_direction)
        across_strip = painted_normal - line_direction * along_strip
        if across_strip.length > 0.2:
            debug(
                "paint is a thin strip: gate axis taken from the painted faces' normal"
            )
            return across_strip.normalized()

    debug("paint is a thin strip and its faces disagree: gate axis chosen by flatness")
    return best_axis_in_plane(M, normal_a, normal_b)


def compute_gate_plane_axis(obj, bm, min_weight=0.02):
    """
    Decide which local-space axis of obj the painted gate-priority area faces.
    orient_part uses the plane point and has_priority (the axis is no longer
    used to orient the part, which lies flat first).
      1. the painted vertices are fitted with a plane, and the plane's normal is the axis
      2. if the paint is a thin strip the plane is ambiguous, so the direction the
         painted faces actually face is used (axis_for_line_shaped_paint)

    Returns (axis, plane_point_local, has_priority):
      axis             - unit Vector (local space) the gate area faces
      plane_point_local- local-space point where the gate should touch the part
      has_priority      - False if nothing was painted (axis then just minimises
                           vertical surface area for the whole piece, no gate constraint)
    """
    weighted_pts = get_weighted_vertices_local(obj, min_weight=min_weight)
    M = face_area_normal_tensor(bm)
    has_priority = len(weighted_pts) > 0

    if len(weighted_pts) == 0:
        axis = best_flat_axis(M)
        centroid = Vector((0.0, 0.0, 0.0))
        if obj.data.vertices:
            centroid = sum((v.co for v in obj.data.vertices), Vector()) / len(
                obj.data.vertices
            )
        return axis, centroid, has_priority

    if len(weighted_pts) == 1:
        # A single point can't define a plane -- orientation is fully free, so
        # just minimise vertical area, but still bring that one point to Z=0.
        axis = best_flat_axis(M)
        return axis, weighted_pts[0][0].copy(), has_priority

    fit = fit_weighted_plane(weighted_pts)
    if fit["degenerate"]:
        axis = axis_for_line_shaped_paint(obj, M, fit, min_weight)
    else:
        axis = fit["normal"]

    return axis, fit["centroid"], has_priority


def orient_part(context, obj, min_weight, face_dir, avoid_faces=frozenset()):
    """
    Lay the part flat (its thinnest direction along Z), then turn it around Z
    so the painted gate area faces face_dir.

    Turns the object around Z picks the angle where the most
    painted surface (weighted by paint strength and area) points back at a
    gate's end cap, so a gate coming in along -face_dir can sit on it.

    Faces in avoid_faces (painted "avoid") never count as somewhere to aim a
    gate. Face indices don't change when the rotation is baked in, so the same
    set stays valid for the rest of the build.

    Returns (painted_point, has_priority, gate_can_face):
      painted_point - local position of the painted spot after rotating
      has_priority  - False if nothing was painted
      gate_can_face - False if, with the part lying flat, no painted face can
                      point at a gate (for example only the top was painted)
    """
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    context.view_layer.objects.active = obj

    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

    # Read the heatmap
    bm = mesh_utils.get_bmesh(obj)
    _axis, plane_point, has_priority = compute_gate_plane_axis(
        obj, bm, min_weight=min_weight
    )

    thin_axis, thickness = find_thinnest_axis(obj)

    if has_priority:
        normals, strengths = get_painted_face_normals(obj, min_weight, avoid_faces)
    else:
        # Nothing painted: aim the largest flat patch on the part's sides
        axis, plane_point = find_flat_gate_region(
            bm, up_axis=thin_axis, avoid_faces=avoid_faces
        )
        normals = np.array([[axis.x, axis.y, axis.z]])
        strengths = np.array([1.0])

    if obj.mode != "EDIT":
        bm.free()

    z_axis = Vector((0.0, 0.0, 1.0))
    target = face_dir.normalized()

    # Try both ways up, and keep whichever lets the paint face the gate best
    rotation = None
    best_score = 0.0
    for up in (thin_axis, -thin_axis):
        flatten = up.rotation_difference(z_axis)
        flat_normals = normals @ np.array(flatten.to_matrix()).T
        angle, score = best_turn_toward(flat_normals, strengths, target)
        if score > best_score:
            best_score = score
            rotation = Quaternion(z_axis, angle) @ flatten

    gate_can_face = rotation is not None
    if not gate_can_face:
        # No painted face can point at a gate once the part lies flat, so at
        # least turn the side the paint is on toward the injection point
        flatten = thin_axis.rotation_difference(z_axis)
        verts = [v.co for v in obj.data.vertices]
        centre = sum(verts, Vector()) / len(verts)
        offset = flatten @ (plane_point - centre)
        angle = 0.0
        if offset.xy.length > 1e-6:
            angle = math.atan2(target.y, target.x) - math.atan2(offset.y, offset.x)
        rotation = Quaternion(z_axis, angle) @ flatten

    # Apply the rotation and bake it into the mesh
    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = rotation
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)

    mn, mx = local_bounds(obj)
    debug(
        f"part '{obj.name}': thinnest width {thickness:.2f}, "
        f"Z extent after {mx.z - mn.z:.2f}, gate facing score {best_score:.3f}"
    )

    # Track where the painted spot ended up, so the layout can put it at Z=0
    painted_point = rotation @ plane_point
    return painted_point, has_priority, gate_can_face


def find_thinnest_axis(obj):
    """
    The direction (local space) in which obj is thinnest, and its width there.

    The thinnest direction of a shape is (almost always) at right angles to one
    of the faces of its convex hull, so every hull face normal is tried, plus
    the three principal axes of the vertices as a fallback. Width along a
    direction is the distance between the two furthest-apart vertices measured
    along it, so dense detail in one area doesn't skew the answer.

    Returns (axis: Vector, width: float).
    """
    vertex_count = len(obj.data.vertices)
    if vertex_count == 0:
        return Vector((0.0, 0.0, 1.0)), 0.0

    coords = np.empty(vertex_count * 3)
    obj.data.vertices.foreach_get("co", coords)
    points = coords.reshape(-1, 3)

    candidates = []
    if vertex_count >= 4:
        bm = bmesh.new()
        for v in obj.data.vertices:
            bm.verts.new(v.co)
        try:
            hull = bmesh.ops.convex_hull(bm, input=bm.verts[:])
            for element in hull["geom"]:
                if isinstance(element, bmesh.types.BMFace):
                    element.normal_update()
                    if element.normal.length > 0.5:
                        candidates.append(element.normal.normalized()[:])
        except (RuntimeError, ValueError):
            pass  # flat or degenerate mesh, the principal axes below still work
        bm.free()

    centred = points - points.mean(axis=0)
    _eigvals, eigvecs = np.linalg.eigh(centred.T @ centred)
    candidates.extend(eigvecs.T.tolist())

    directions = np.array(candidates)
    projected = points @ directions.T
    widths = projected.max(axis=0) - projected.min(axis=0)
    best = int(np.argmin(widths))
    return Vector(directions[best]).normalized(), float(widths[best])


def best_turn_toward(
    normals, strengths, target, steps=72, max_angle_deg=GATE_MAX_FACING_ANGLE_DEG
):
    """
    Find the turn around Z that points the most surface at target.

    A face only counts if, after turning, its normal is within max_angle_deg of
    target (it faces the end cap of a gate coming in along -target), and it
    counts more the closer it is. normals is (N, 3), strengths is (N,).

    Returns (angle, score). A score of 0 means no face can be turned to face target.
    """
    if len(normals) == 0:
        return 0.0, 0.0

    angles = np.linspace(0.0, 2.0 * math.pi, steps, endpoint=False)
    cos_a = np.cos(angles)[:, None]
    sin_a = np.sin(angles)[:, None]
    nx, ny, nz = normals[:, 0], normals[:, 1], normals[:, 2]

    # Every normal turned by every angle, dotted with target: (steps, N)
    turned_x = cos_a * nx - sin_a * ny
    turned_y = sin_a * nx + cos_a * ny
    dots = turned_x * target.x + turned_y * target.y + nz * target.z

    margin = np.maximum(0.0, dots - math.cos(math.radians(max_angle_deg)))
    scores = margin @ strengths
    best = int(np.argmax(scores))
    return float(angles[best]), float(scores[best])


def local_bounds(obj):
    """
    Get the smallest and largest corner of the part's bounding box.
    Only accurate once rotation/scale have been baked into the mesh.
    """
    pts = [Vector(c) for c in obj.bound_box]
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return mn, mx


def find_flat_gate_region(
    bm, spread_deg=15.0, up_axis=None, max_tilt_deg=10.0, avoid_faces=frozenset()
):
    """
    Find the largest connected, flat patch on the part.
    A patch is flat when every face in it points within spread_deg of the
    face the patch started from. Studs, ridges and panel edges change the
    direction quickly, so they stop a patch from growing.

    If up_axis is given (the direction that will end up as Z), only faces on
    the part's sides are used: faces tilted more than max_tilt_deg from
    horizontal can't face a gate, which runs (roughly) along the ground.

    Faces in avoid_faces (painted "avoid") are left out, unless that would
    leave nothing at all.
    """
    bm.faces.ensure_lookup_table()
    bm.normal_update()
    all_faces = list(bm.faces)

    if up_axis is not None:
        max_vertical = math.sin(math.radians(max_tilt_deg))
        side_faces = [
            f for f in all_faces if abs(f.normal.dot(up_axis)) <= max_vertical
        ]
        if side_faces:
            all_faces = side_faces

    if avoid_faces:
        allowed_faces = [f for f in all_faces if f.index not in avoid_faces]
        if allowed_faces:
            all_faces = allowed_faces
    allowed = {f.index for f in all_faces}

    # Smallest dot product two normals can have and still count as "the same direction"
    min_dot = math.cos(math.radians(spread_deg))

    # Start patches from the biggest faces first, so patches begin on flat areas
    seed_order = sorted(all_faces, key=lambda f: f.calc_area(), reverse=True)

    visited = set()
    best_patch = []
    best_area = 0.0

    for seed_face in seed_order:
        if seed_face.index in visited:
            continue

        seed_normal = seed_face.normal.copy()
        patch = []
        patch_area = 0.0

        # Flood fill outward from the seed face over shared edges
        to_check = [seed_face]
        visited.add(seed_face.index)

        while len(to_check) > 0:
            face = to_check.pop()
            patch.append(face)
            patch_area += face.calc_area()

            for edge in face.edges:
                for neighbour in edge.link_faces:
                    if neighbour.index in visited or neighbour.index not in allowed:
                        continue

                    # Only join the patch if it points the same way as the seed
                    if neighbour.normal.dot(seed_normal) >= min_dot:
                        visited.add(neighbour.index)
                        to_check.append(neighbour)

        if patch_area > best_area:
            best_area = patch_area
            best_patch = patch

    # if the mesh had no faces at all, give a harmless default
    if len(best_patch) == 0:
        return Vector((0.0, 0.0, 1.0)), Vector((0.0, 0.0, 0.0))

    # Axis: the area-weighted average direction of the patch
    axis_sum = Vector((0.0, 0.0, 0.0))
    for face in best_patch:
        axis_sum += face.normal * face.calc_area()
    axis = axis_sum.normalized()

    # Middle of the patch: the area-weighted average of the face centres
    middle_sum = Vector((0.0, 0.0, 0.0))
    for face in best_patch:
        middle_sum += face.calc_center_median() * face.calc_area()
    patch_middle = middle_sum / best_area

    # Gate point: the face centre closest to that middle, so it sits on the part
    point = best_patch[0].calc_center_median()
    closest_distance = (point - patch_middle).length
    for face in best_patch:
        centre = face.calc_center_median()
        distance = (centre - patch_middle).length
        if distance < closest_distance:
            closest_distance = distance
            point = centre

    return axis, point


#  QUADRANT LAYOUT
# Parts go in rows, moving away from the injection sprue, mirrored into each
# quadrant. A row wraps once it would go past max_row_width.


class Bounds(NamedTuple):
    """World-space bounding box of a placed part (or the frame) in XY."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float


@dataclass
class PlacedPart:
    """A part after it has been oriented and moved to its place on the sprue."""

    obj: object
    bounds: Bounds
    size: Vector  # bounding box size (x, y, z)
    near_edge_x: float  # X of the edge facing the injection point
    far_edge_x: float  # X of the edge facing away from it
    face_dir: Vector  # the direction gate 1 comes in from (the painted area faces it)
    side_y: float  # +1 or -1: which side of the X trunk the part is on
    painted_point: Vector  # local position of the painted spot
    has_priority: bool  # False if nothing was painted
    gate_can_face: bool  # False if no painted face can point at a gate once lying flat


class QuadrantLayout:
    """Places parts one after another in rows inside one quadrant of the sprue."""

    def __init__(self, sign, config):
        self.sign = sign
        self.config = config
        # Parts turn their painted area to face back toward the injection point
        self.face_dir = Vector((-sign.x, 0.0, 0.0))

        # Start the layout just outside the injection cylinder
        # Offsets are always positive, the sign flips them into the quadrant
        self.start = config.injection_diameter / 2 + config.runner_spacing
        self.offset_x = self.start
        self.offset_y = self.start
        self.row_height = (
            0.0  # tallest part in the current row (used to move to the next row)
        )

    def add_part(self, context, part_obj, avoid_faces):
        """
        Lay the part flat with its painted area facing face_dir, then move it
        to the next free spot in the row, with the painted spot at Z = 0.
        Returns a PlacedPart.
        """
        config = self.config
        sign = self.sign

        painted_point, has_priority, gate_can_face = orient_part(
            context, part_obj, config.min_weight, self.face_dir, avoid_faces
        )

        # Get the part's size and centre from its bounding box
        mn, mx = local_bounds(part_obj)
        dim_x, dim_y = mx.x - mn.x, mx.y - mn.y
        centre_x = (mn.x + mx.x) / 2
        centre_y = (mn.y + mx.y) / 2

        # If this part would go past the work area, start a new row
        # (row_height > 0 stops an empty row from wrapping)
        if self.offset_x + dim_x > config.max_row_width and self.row_height > 0:
            self.offset_y += self.row_height + config.runner_spacing
            self.offset_x = self.start
            self.row_height = 0.0

        # Where the middle of the part should sit, mirrored into this quadrant
        target_x = (self.offset_x + dim_x / 2) * sign.x
        target_y = (self.offset_y + dim_y / 2) * sign.y

        # move part and place painted spot at z=0
        part_obj.location = Vector(
            (
                target_x - centre_x,
                target_y - centre_y,
                -painted_point.z,
            )
        )

        # Where the part's bounding box sits in world space
        bounds = Bounds(
            mn.x + part_obj.location.x,
            mx.x + part_obj.location.x,
            mn.y + part_obj.location.y,
            mx.y + part_obj.location.y,
        )

        # Which edge of the part faces the injection point depends on the quadrant
        if sign.x > 0:
            near_edge_x, far_edge_x = bounds.x_min, bounds.x_max
        else:
            near_edge_x, far_edge_x = bounds.x_max, bounds.x_min

        # Gate placement reads obj.matrix_world, so make it current
        context.view_layer.update()

        # Move along the row for the next part
        self.offset_x += dim_x + config.runner_spacing
        self.row_height = max(self.row_height, dim_y)

        return PlacedPart(
            obj=part_obj,
            bounds=bounds,
            size=Vector((dim_x, dim_y, mx.z - mn.z)),
            near_edge_x=near_edge_x,
            far_edge_x=far_edge_x,
            face_dir=self.face_dir,
            side_y=sign.y,
            painted_point=painted_point,
            has_priority=has_priority,
            gate_can_face=gate_can_face,
        )
