#  GATES
# Step 4 of the build. Finds where a gate's end cap sits flat on a part
# (gate_cap_hits), searches painted and unpainted faces for the best gate
# tips, and builds the gate cylinders for every placed part (add_part_gates).

import math
from dataclasses import dataclass

import bmesh
import bpy
from mathutils import Vector

from ... import mesh_utils
from ...priority_brush.utils import find_painted_clusters, get_painted_faces
from .common_utils import GATE_MAX_FACING_ANGLE_DEG, debug


def add_gate_cylinder(collection, base_point, tip_point, diameter, name, embed=0.0):
    """
    Build a cylinder stub precisely from base_point to tip_point using bmesh,
    placing all vertices at exact world positions so no rotation transform is needed.
    base_point lives on the frame inner face; tip_point lives on the piece surface.
    embed pushes the tip this many mm further along the gate, so the end of the
    gate sinks slightly into the part instead of only touching its surface.
    Returns the new object, or None if the two points are too close.
    """

    direction = tip_point - base_point
    length = direction.length
    if length < 0.001:
        return None

    dir_norm = direction.normalized()
    tip_point = tip_point + dir_norm * embed

    # Build a pair of axes perpendicular to dir_norm so we can fan out the ring of verts
    if abs(dir_norm.x) < 0.9:
        arbitrary = Vector((1.0, 0.0, 0.0))
    else:
        arbitrary = Vector((0.0, 1.0, 0.0))

    perp1 = dir_norm.cross(arbitrary).normalized()
    perp2 = dir_norm.cross(perp1).normalized()

    radius = diameter / 2.0
    segments = 8

    bm = bmesh.new()
    base_verts = []
    tip_verts = []

    for i in range(segments):
        angle = 2.0 * math.pi * i / segments
        offset = perp1 * (radius * math.cos(angle)) + perp2 * (radius * math.sin(angle))
        base_verts.append(bm.verts.new(base_point + offset))
        tip_verts.append(bm.verts.new(tip_point + offset))

    # Side faces (winding so normals face outward)
    for i in range(segments):
        ni = (i + 1) % segments
        bm.faces.new([base_verts[i], base_verts[ni], tip_verts[ni], tip_verts[i]])

    # End caps
    bm.faces.new(list(reversed(base_verts)))
    bm.faces.new(tip_verts)

    bm.normal_update()

    mesh = bpy.data.meshes.new(name + "_mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    # Object at world origin — all verts are already in world space
    gate_obj = bpy.data.objects.new(name, mesh)
    gate_obj.location = (0.0, 0.0, 0.0)
    collection.objects.link(gate_obj)

    return gate_obj


#  GATE FIT


# How many points around the rim of the gate's end cap get tested (plus one in the middle)
GATE_FIT_RIM_SAMPLES = 8


def faces_gate(normal, gate_direction, max_angle_deg=GATE_MAX_FACING_ANGLE_DEG):
    """
    True if a surface with this normal faces the end cap of a gate running in
    gate_direction, i.e. the normal points back along the gate to within
    max_angle_deg. Both vectors must be in the same space.
    """
    return -normal.dot(gate_direction) >= math.cos(math.radians(max_angle_deg))


def gate_fit_score(
    obj, base, tip, radius, depth_tolerance=0.5, max_angle_deg=GATE_MAX_FACING_ANGLE_DEG
):
    """How much of the gate's end cap sits on the part (see gate_cap_hits)."""
    fit, _avoid_hits = gate_cap_hits(
        obj,
        base,
        tip,
        radius,
        depth_tolerance=depth_tolerance,
        max_angle_deg=max_angle_deg,
    )
    return fit


def gate_cap_hits(
    obj,
    base,
    tip,
    radius,
    avoid_faces=frozenset(),
    depth_tolerance=0.5,
    max_angle_deg=GATE_MAX_FACING_ANGLE_DEG,
):
    """
    Returns (fit, avoid_hits).

    fit: how much of the gate's flat end cap would sit on the part, from 0.0 to 1.0.
    avoid_hits: how many of the sample rays hit a face in avoid_faces (painted
    "avoid" by the user). Any hit means the gate would touch or pass over an
    avoid area, so callers should treat avoid_hits > 0 as a last resort.

    The gate is a cylinder from base to tip. We test the middle of the end cap
    plus GATE_FIT_RIM_SAMPLES points around its rim. Each test shoots a ray
    from the gate's base, parallel to the gate, at the part. A sample passes if:
      1. The ray reaches the part at about the depth of the tip. If it hits
         something sooner, the path is blocked or the surface steps up (a
         ridge, a spike). If it hits later or not at all, the surface falls
         away (an edge, a hole). depth_tolerance is in mm.
      2. The surface there faces the gate's end cap (its normal points back
         along the gate) to within max_angle_deg, so it is not a steep slope,
         the side of something, or the inside of the part.

    1.0 means the whole cap sits on flat surface, 0.5 means half of it hangs
    over an edge or step, 0.0 means the gate misses the part.

    base and tip are world space. The part must already be placed and
    context.view_layer.update() called so obj.matrix_world is current.
    """
    gate_vector = tip - base
    gate_length = gate_vector.length
    if gate_length < 1e-6:
        return 0.0
    direction = gate_vector.normalized()

    # Two directions at right angles to the gate, used to place the rim samples
    helper = Vector((0.0, 0.0, 1.0))
    if abs(direction.dot(helper)) > 0.9:
        helper = Vector((0.0, 1.0, 0.0))
    side_u = direction.cross(helper).normalized()
    side_v = direction.cross(side_u).normalized()

    # Where each sample ray starts, relative to the middle of the base
    offsets = [Vector((0.0, 0.0, 0.0))]
    for i in range(GATE_FIT_RIM_SAMPLES):
        angle = 2.0 * math.pi * i / GATE_FIT_RIM_SAMPLES
        offsets.append(
            side_u * (radius * math.cos(angle)) + side_v * (radius * math.sin(angle))
        )

    # ray_cast works in the object's local space, so convert
    to_local = obj.matrix_world.inverted()
    direction_local = (to_local.to_3x3() @ direction).normalized()

    passed = 0
    avoid_hits = 0
    for offset in offsets:
        origin_local = to_local @ (base + offset)

        # Only look a little past the tip: anything deeper than that is a drop-off
        hit, hit_location, hit_normal, hit_index = obj.ray_cast(
            origin_local, direction_local, distance=gate_length + depth_tolerance
        )
        if not hit:
            continue

        # Counted whatever the depth: a ray stopped early by an avoid face means
        # the gate would run into that surface on its way in
        if hit_index in avoid_faces:
            avoid_hits += 1

        hit_distance = (hit_location - origin_local).length
        if abs(hit_distance - gate_length) > depth_tolerance:
            continue

        # Signed on purpose: a normal pointing along the gate means the ray hit
        # a back face (it started inside the part, or the normals are flipped)
        if not faces_gate(hit_normal.normalized(), direction_local, max_angle_deg):
            continue

        passed += 1

    return passed / len(offsets), avoid_hits


#  GATE TIP SEARCH


def find_best_gate_tip(
    obj,
    base_x,
    painted_faces,
    gate_radius,
    min_fit,
    max_slope,
    max_candidates=150,
    avoid_faces=frozenset(),
):
    """
    Look through the painted faces for the best place to land a gate.
    painted_faces is [(weight, centre_world, normal_world), ...] from
    get_painted_faces / find_painted_clusters. Each entry may carry a 4th item,
    the face index, so faces painted "avoid" (in avoid_faces) can be skipped.
    base_x is where the gate starts (the gap just outside the part's edge).

    A candidate is only considered if the gate to it wouldn't be steeper than
    max_slope, and if the face points back at the gate's end cap (faces_gate).
    That rules out faces a gate could only reach by going through the part,
    without spending a ray cast on them.

    Candidates whose gate touches no avoid face ("clean") always beat ones
    that do. Among clean candidates where the gate fits (fit >= min_fit) the
    one with the strongest paint wins, with a small preference for flatter
    gates. If none of them fit, the clean candidate that fits best is returned
    instead. Only if there is no clean candidate at all is a gate that touches
    avoid returned: the one touching it least, then the best fitting.
    If no face points at the gate at all, the best of the others is returned,
    so the part still gets a gate (its low fit gets reported as a warning).

    Returns (tip, fit, avoid_hits): the tip is a world Vector, fit is its
    gate_fit_score and avoid_hits how many sample rays hit an avoid face.
    Returns (None, 0.0, 0) if there was nothing to test.
    """
    # Painted areas can have thousands of faces, so test an evenly spread sample
    candidates = [
        face for face in painted_faces if len(face) < 4 or face[3] not in avoid_faces
    ]
    if len(candidates) > max_candidates:
        step = len(candidates) // max_candidates
        candidates = candidates[::step]

    best_passing_tip = None
    best_passing_quality = None
    best_passing_fit = 0.0
    best_clean_tip = None
    best_clean_fit = -1.0
    best_dirty = None  # (avoid_hits, -fit, tip): smallest is the least bad
    facing_tested = 0
    not_facing = []  # centres of faces that don't point at the gate

    def consider_fallback(centre, fit, avoid_hits):
        nonlocal best_clean_tip, best_clean_fit, best_dirty
        if avoid_hits == 0:
            if fit > best_clean_fit:
                best_clean_fit = fit
                best_clean_tip = centre
        elif best_dirty is None or (avoid_hits, -fit) < best_dirty[:2]:
            best_dirty = (avoid_hits, -fit, centre)

    for candidate in candidates:
        weight, centre, normal = candidate[:3]
        base = Vector((base_x, centre.y, 0.0))

        # Gates start at Z = 0, so a tip far above or below is a steep gate
        horizontal = abs(centre.x - base_x)
        if horizontal < 1e-6:
            continue
        slope = abs(centre.z) / horizontal
        if slope > max_slope:
            continue

        if not faces_gate(normal, (centre - base).normalized()):
            not_facing.append(centre)
            continue

        facing_tested += 1
        fit, avoid_hits = gate_cap_hits(
            obj, base, centre, gate_radius, avoid_faces=avoid_faces
        )
        consider_fallback(centre, fit, avoid_hits)

        if fit >= min_fit and avoid_hits == 0:
            quality = weight - 0.25 * (slope / max_slope)
            if best_passing_quality is None or quality > best_passing_quality:
                best_passing_quality = quality
                best_passing_tip = centre
                best_passing_fit = fit

    # Nothing points at the gate: fall back to the best of the rest
    if facing_tested == 0:
        for centre in not_facing:
            base = Vector((base_x, centre.y, 0.0))
            fit, avoid_hits = gate_cap_hits(
                obj, base, centre, gate_radius, avoid_faces=avoid_faces
            )
            consider_fallback(centre, fit, avoid_hits)

    debug(
        "gate tip search:",
        len(candidates),
        "candidate faces,",
        facing_tested,
        "facing the gate, best clean fit =",
        round(best_clean_fit, 2),
        "| fallback touching avoid:",
        best_dirty is not None,
    )

    if best_passing_tip is not None:
        return best_passing_tip, best_passing_fit, 0
    # A clean gate that misses the part entirely (fit 0) is no use, so in that
    # case a gate touching avoid is the better last resort
    if best_clean_tip is not None and (best_clean_fit > 0.0 or best_dirty is None):
        return best_clean_tip, best_clean_fit, 0
    if best_dirty is not None:
        avoid_hits, neg_fit, tip = best_dirty
        return tip, -neg_fit, avoid_hits
    return None, 0.0, 0


def faces_as_gate_candidates(obj, ranked, avoid_faces=frozenset()):
    """
    Turn rank_gate_faces output into find_best_gate_tip candidates
    [(weight, centre_world, normal_world, face_index), ...]. Better ranked
    faces (lower score) get a higher weight, so find_best_gate_tip prefers them.
    """
    rotation = obj.matrix_world.to_3x3()
    candidates = []
    for score, face_index, centre in ranked:
        if face_index in avoid_faces:
            continue
        normal = (rotation @ obj.data.polygons[face_index].normal).normalized()
        candidates.append((-score, centre, normal, face_index))
    return candidates


def find_clean_gate_tip(
    obj,
    toward_dir,
    base_x,
    other_base_x,
    gate_radius,
    min_fit,
    max_slope,
    avoid_faces,
):
    """
    Search the whole side of the part facing toward_dir (painted or not) for a
    gate tip that stays off avoid_faces. Used when the usual gate 1 spot
    touches an avoid area.

    Returns (tip, fit, avoid_hits) like find_best_gate_tip.
    """
    curvatures = get_face_curvatures(obj)
    ranked = rank_gate_faces(
        obj,
        curvatures,
        toward_dir.normalized(),
        base_x,
        other_base_x,
        max_slope,
        avoid_faces=avoid_faces,
    )
    candidates = faces_as_gate_candidates(obj, ranked, avoid_faces)
    debug(f"clean gate search on '{obj.name}': {len(candidates)} allowed faces")
    return find_best_gate_tip(
        obj,
        base_x,
        candidates,
        gate_radius,
        min_fit,
        max_slope,
        avoid_faces=avoid_faces,
    )


def rank_gate_faces(
    obj,
    curvatures,
    toward_dir,
    base_x,
    other_base_x,
    max_slope,
    avoid_faces=frozenset(),
):
    """
    Score every face on obj that could take a gate coming in from one side.
    toward_dir is the direction that side faces (world space).
    base_x is where gates on this side start, other_base_x is where gates on
    the opposite side start.

    Returns a list of (score, face_index, face_centre_world), best first.
    A LOWER score is better.
    """
    mesh = obj.data
    matrix = obj.matrix_world
    rotation = matrix.to_3x3()
    side_to_side = base_x - other_base_x
    min_alignment = math.cos(math.radians(GATE_MAX_FACING_ANGLE_DEG))

    ranked = []
    for poly in mesh.polygons:
        if poly.index in avoid_faces:
            continue

        # The face has to point out of this side of the part, as closely as
        # gate_fit_score will demand, or the test would be wasted on it
        normal_world = (rotation @ poly.normal).normalized()
        alignment = normal_world.dot(toward_dir)
        if alignment < min_alignment:
            continue

        centre_world = matrix @ poly.center

        # Gates are straight lines from the base (Z = 0) to the face centre
        # Skip faces that would need a gate steeper than max_slope
        horizontal_distance = abs(centre_world.x - base_x)
        horizontal_distance = max(horizontal_distance, 1e-6)
        slope = abs(centre_world.z) / horizontal_distance
        if slope > max_slope:
            continue

        # How far toward this side the face is: 0 = other side, 1 = this side
        if abs(side_to_side) > 1e-6:
            depth = (centre_world.x - other_base_x) / side_to_side
        else:
            depth = 0.0

        # Curvature of the face (flat faces make better gates)
        if poly.index < len(curvatures):
            curvature = curvatures[poly.index]
        else:
            curvature = 0.5

        # Lower is better: flat, facing the right way, far across the part, gentle slope
        score = (
            (0.20 * curvature)
            - (0.15 * alignment)
            - (0.45 * depth)
            + (0.20 * slope / max_slope)
        )
        ranked.append((score, poly.index, centre_world))

    # Sorts by score first (face_index is unique, so ties never reach the Vector)
    ranked.sort()
    return ranked


def is_too_close(point, taken_points, min_gap):
    """True if point is closer than min_gap to any gate tip we already placed."""
    for taken in taken_points:
        distance = (point - taken).length
        if distance < min_gap:
            return True
    return False


def get_face_curvatures(obj):
    """Curvature of every face of obj, as a list indexed by face number."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    curvatures = mesh_utils.compute_face_curvature(bm)
    bm.free()
    return curvatures


def region_has_gate(region, taken_tips, tolerance=0.01):
    """
    True if one of the gate tips we already placed sits on this painted region.
    Gate tips are always the centre of a painted face, so a region "has" a gate
    when one of its face centres is (almost exactly) at a tip.
    """
    for _weight, centre, _normal in region:
        for tip in taken_tips:
            if (centre - tip).length < tolerance:
                return True
    return False


def find_extra_gates(
    obj,
    existing_tips,
    count,
    near_dir,
    min_weight,
    base_x_near,
    base_x_far,
    gate_radius,
    min_fit,
    fallback_fit,
    min_gap=10.0,
    min_painted_gap=10.0,
    max_slope=1.0,
    max_tries=120,
    avoid_faces=frozenset(),
):
    """
    Pick up to `count` extra gate tips on a part that already has gate(s) at
    existing_tips. Everything is world space, so the part must already be placed
    and context.view_layer.update() called so obj.matrix_world is current.

    Order of preference:
      1. Other painted regions. Each region is searched for the spot where the
         gate fits best (find_best_gate_tip). Regions with no gate on them come
         first, strongest paint first. A region that already has a gate is only
         used again for faces at least min_gap away from every gate.
      2. Unpainted faces on the FAR side of the part (facing away from near_dir).
      3. If the far side has nothing usable, the same search on the near side.

    Every candidate is scored with gate_fit_score for a gate of radius gate_radius
    (which also checks the path to it is clear):
      - fit >= min_fit      -> used straight away
      - fit >= fallback_fit -> kept as a backup, only used if there would
                               otherwise be fewer than `count` gates
      - anything lower      -> rejected

    Spacing between gates:
      - painted regions with no gate yet: faces must be min_painted_gap from every gate
      - everything else: faces must be min_gap from every gate

    Unpainted faces are tested at most max_tries times per side, and only one
    face per small patch of surface (neighbouring faces would all give the same answer).

    base_x_near / base_x_far are the X positions where a gate on that side would
    start (just outside the part's edge, in the gap between parts).

    Faces in avoid_faces (painted "avoid") are never candidates, and a gate
    whose end cap would touch one is only used as a last resort, after every
    clean backup (fewest avoid hits first, then best fit).

    Returns [(tip_world, side, touches_avoid), ...] where side = +1 means the
    gate comes in from the near (injection) side and -1 means it comes in from
    the far side, and touches_avoid is True for a last-resort gate.
    """
    taken = list(existing_tips)
    picked = []
    backups = []
    avoid_backups = []  # (avoid_hits, fit, tip, side) for gates touching avoid

    def keep(tip, side, fit, avoid_hits):
        """Sort a scored candidate into picked / backups / avoid_backups."""
        if fit < fallback_fit:
            return "rejected"
        if avoid_hits > 0:
            avoid_backups.append((avoid_hits, fit, tip, side))
            return "kept as a last resort (touches avoid)"
        if fit >= min_fit:
            picked.append((tip, side, False))
            taken.append(tip)
            return "accepted"
        backups.append((fit, tip, side))
        return "kept as a backup"

    debug(
        f"extra gates for '{obj.name}': want {count}, gate spacing {min_gap:.1f} mm "
        f"({min_painted_gap:.1f} mm for new painted regions)"
    )

    # other painted regions (the user told us where they want gates)
    painted_regions = find_painted_clusters(obj, min_weight, avoid_faces)

    # Regions with no gate on them go first
    regions_to_try = []
    for region in painted_regions:
        if not region_has_gate(region, taken):
            regions_to_try.append((region, min_painted_gap, "no gate yet"))
    for region in painted_regions:
        if region_has_gate(region, taken):
            regions_to_try.append((region, min_gap, "already has a gate"))

    debug(len(painted_regions), "painted region(s) found")

    for region_number, (region, gap, description) in enumerate(regions_to_try, start=1):
        if len(picked) >= count:
            break

        # Leave out faces that are too close to a gate we already have
        usable_faces = []
        for weight, centre, normal in region:
            if not is_too_close(centre, taken, gap):
                usable_faces.append((weight, centre, normal))

        debug(
            f"painted region {region_number} ({description}): {len(region)} faces, "
            f"{len(usable_faces)} at least {gap:.1f} mm from existing gates"
        )
        if not usable_faces:
            continue

        tip, fit, avoid_hits = find_best_gate_tip(
            obj,
            base_x_near,
            usable_faces,
            gate_radius,
            min_fit,
            max_slope,
            avoid_faces=avoid_faces,
        )
        if tip is None:
            debug(
                "painted region skipped: every face in it needs a gate that is too steep"
            )
            continue

        outcome = keep(tip, +1, fit, avoid_hits)
        debug(f"painted region gate {outcome}, fit = {fit:.2f}")

    # unpainted faces, far side first and then the near side
    if len(picked) < count:
        curvatures = get_face_curvatures(obj)

        near_dir = near_dir.normalized()
        far_dir = -near_dir

        # Only test one face per patch of surface this big
        test_spacing = gate_radius * 6.0

        # (side, direction that side faces, where its gates start, where the other side's gates start)
        sides_to_try = [
            (-1, far_dir, base_x_far, base_x_near),
            (+1, near_dir, base_x_near, base_x_far),
        ]

        for side, toward_dir, base_x, other_base_x in sides_to_try:
            if len(picked) >= count:
                break

            ranked = rank_gate_faces(
                obj,
                curvatures,
                toward_dir,
                base_x,
                other_base_x,
                max_slope,
                avoid_faces=avoid_faces,
            )

            tries = 0
            best_fit_seen = 0.0
            tested_patches = set()
            for _score, _poly_index, centre in ranked:
                if len(picked) >= count:
                    break
                if tries >= max_tries:
                    break
                if is_too_close(centre, taken, min_gap):
                    continue

                # The best ranked faces are usually neighbours on the same patch,
                # which would all give the same answer, so test one per patch
                patch = (
                    int(centre.x // test_spacing),
                    int(centre.y // test_spacing),
                    int(centre.z // test_spacing),
                )
                if patch in tested_patches:
                    continue
                tested_patches.add(patch)

                tries += 1
                base = Vector((base_x, centre.y, 0.0))
                fit, avoid_hits = gate_cap_hits(
                    obj, base, centre, gate_radius, avoid_faces=avoid_faces
                )
                best_fit_seen = max(best_fit_seen, fit)
                keep(centre, side, fit, avoid_hits)

            if side < 0:
                side_name = "far"
            else:
                side_name = "near"
            debug(
                f"{side_name} side: {len(ranked)} faces could face the gate, "
                f"{tries} patches tested, best fit = {best_fit_seen:.2f}"
            )

    # if not enough perfect gates, use the best of the backups
    if len(picked) < count and backups:
        backups.sort(key=lambda backup: backup[0], reverse=True)
        for fit, tip, side in backups:
            if len(picked) >= count:
                break
            if is_too_close(tip, taken, min_gap):
                continue
            debug("using a backup gate, fit =", round(fit, 2))
            picked.append((tip, side, False))
            taken.append(tip)

    # Still short: last resort, gates that touch an avoid area
    if len(picked) < count and avoid_backups:
        avoid_backups.sort(key=lambda backup: (backup[0], -backup[1]))
        for avoid_hits, fit, tip, side in avoid_backups:
            if len(picked) >= count:
                break
            if is_too_close(tip, taken, min_gap):
                continue
            debug(
                f"using a gate that touches avoid ({avoid_hits} ray(s)), fit = {fit:.2f}"
            )
            picked.append((tip, side, True))
            taken.append(tip)

    debug(f"extra gates for '{obj.name}': placed {len(picked)} of {count}")
    return picked


#  GATING A PLACED PART
# Gate 1 runs from the gap on the near side of the part (facing the injection
# point) to the painted spot. Bigger parts get extra gates, one for every
# gate_volume_step of volume.


@dataclass
class PartGates:
    """Everything add_part_gates built for one part, and how well it went."""

    objects: list  # gate cylinder objects
    feeder_jobs: list  # (gate_base, side_y, extend_dir_x) for every gate
    first_fit: float  # how much of gate 1's end sits on the part
    first_fit_ok: bool  # first_fit reached min_gate_fit
    touched_avoid: bool  # some gate had to touch an avoid-painted area
    extra_wanted: int  # extra gates the volume called for
    extra_placed: int  # extra gates actually placed


def add_part_gates(context, placed, volume, avoid_faces, config):
    """
    Build every gate for a placed part (a layout_utils.PlacedPart): gate 1 on
    the near side, then any extra gates its volume calls for.
    Returns a PartGates.
    """
    first = add_first_gate(context, placed, avoid_faces, config)
    extra_objects, extra_jobs, extra_wanted, extra_avoid = add_extra_gates(
        context, placed, volume, first, avoid_faces, config
    )
    return PartGates(
        objects=first.objects + extra_objects,
        feeder_jobs=first.feeder_jobs + extra_jobs,
        first_fit=first.fit,
        first_fit_ok=first.fit >= config.min_gate_fit,
        touched_avoid=first.touched_avoid or extra_avoid,
        extra_wanted=extra_wanted,
        extra_placed=len(extra_jobs),
    )


@dataclass
class FirstGate:
    objects: list
    feeder_jobs: list
    base: Vector
    tip: Vector
    far_base_x: float  # where a gate coming in from the far side would start
    fit: float
    touched_avoid: bool


def add_first_gate(context, placed, avoid_faces, config):
    """
    Gate 1: runs from just outside the near edge (in the gap between parts)
    to the painted spot on the part. Returns a FirstGate.
    """
    part_obj = placed.obj
    face_dir = placed.face_dir
    gate_radius = config.gate_radius

    gate_base_x = placed.near_edge_x + face_dir.x * config.gate_length

    # This point is the average of every painted vertex. It isn't guaranteed to
    # be on the surface (with two paint blobs it lands between them, inside the part)
    gate_tip = placed.painted_point + part_obj.location

    if placed.has_priority:
        # Look through the painted faces for a spot where the gate really sits flat
        painted_faces = get_painted_faces(part_obj, config.min_weight, avoid_faces)
        better_tip, _best_fit, _avoid_hits = find_best_gate_tip(
            part_obj,
            gate_base_x,
            painted_faces,
            gate_radius,
            config.min_gate_fit,
            config.max_gate_slope,
            avoid_faces=avoid_faces,
        )
        if better_tip is not None:
            gate_tip = better_tip

    gate_base = Vector((gate_base_x, gate_tip.y, 0.0))

    # How much of the gate's end actually sits on the part, and
    # whether it lands on (or runs into) an avoid-painted area
    gate_fit, avoid_hits = gate_cap_hits(
        part_obj, gate_base, gate_tip, gate_radius, avoid_faces
    )

    far_base_x = placed.far_edge_x - face_dir.x * config.gate_length

    touched_avoid = False
    if avoid_hits > 0:
        # The usual spot touches avoid: look anywhere on the near
        # side for one that doesn't, and only keep touching avoid
        # if nothing better exists
        alt_tip, alt_fit, alt_hits = find_clean_gate_tip(
            part_obj,
            face_dir,
            gate_base_x,
            far_base_x,
            gate_radius,
            config.min_gate_fit,
            config.max_gate_slope,
            avoid_faces,
        )
        # A clean gate that misses the part (fit 0) is no use
        alt_usable = alt_tip is not None and (alt_fit > 0.0 or gate_fit == 0.0)
        if alt_usable and (alt_hits, -alt_fit) < (avoid_hits, -gate_fit):
            gate_tip = alt_tip
            gate_fit, avoid_hits = alt_fit, alt_hits
            gate_base = Vector((gate_base_x, gate_tip.y, 0.0))
        touched_avoid = avoid_hits > 0
        debug(
            f"part '{part_obj.name}': gate 1 moved off avoid area: {not touched_avoid}"
        )
    debug(f"part '{part_obj.name}': gate 1 fit = {gate_fit:.2f}")

    objects = []
    gate_obj = add_gate_cylinder(
        context.collection,
        gate_base,
        gate_tip,
        config.gate_diameter,
        f"_gate_{part_obj.name}",
        embed=config.gate_embed_depth,
    )
    if gate_obj:
        objects.append(gate_obj)

    # Every gate needs to be connected to the runners. Gate 1 sits on the near
    # side, so it would extend toward the injection point
    feeder_jobs = [(gate_base, placed.side_y, face_dir.x)]

    return FirstGate(
        objects=objects,
        feeder_jobs=feeder_jobs,
        base=gate_base,
        tip=gate_tip,
        far_base_x=far_base_x,
        fit=gate_fit,
        touched_avoid=touched_avoid,
    )


def add_extra_gates(context, placed, volume, first, avoid_faces, config):
    """
    Extra gates: one more for every gate_volume_step of volume, up to
    max_gates_per_part in total. first is the part's FirstGate.

    Returns (gate objects, feeder jobs, extra gates wanted, touched_avoid).
    There is one feeder job per extra gate placed.
    """
    part_obj = placed.obj
    face_dir = placed.face_dir

    extra_wanted = int(volume // config.gate_volume_step)
    extra_wanted = min(extra_wanted, config.max_gates_per_part - 1)
    if extra_wanted <= 0:
        return [], [], extra_wanted, False

    # Closest two gate tips on the same part are allowed to be
    min_gate_gap = config.min_gate_gap_ratio * placed.size.length

    extra_gates = find_extra_gates(
        part_obj,
        [first.tip],
        extra_wanted,
        face_dir,
        config.min_weight,
        first.base.x,
        first.far_base_x,
        config.gate_radius,
        config.min_gate_fit,
        config.fallback_gate_fit,
        min_gap=min_gate_gap,
        min_painted_gap=config.min_painted_gate_gap,
        max_slope=config.max_gate_slope,
        avoid_faces=avoid_faces,
    )

    objects = []
    feeder_jobs = []
    touched_avoid = False
    for gate_number, (extra_tip, side, extra_avoid) in enumerate(extra_gates, start=2):
        touched_avoid = touched_avoid or extra_avoid
        if side > 0:
            extra_base_x = first.base.x
            extend_dir_x = face_dir.x
        else:
            extra_base_x = first.far_base_x
            extend_dir_x = -face_dir.x
        extra_base = Vector((extra_base_x, extra_tip.y, 0.0))

        extra_gate = add_gate_cylinder(
            context.collection,
            extra_base,
            extra_tip,
            config.gate_diameter,
            f"_gate_{part_obj.name}_{gate_number}",
            embed=config.gate_embed_depth,
        )
        if extra_gate:
            objects.append(extra_gate)
        feeder_jobs.append((extra_base, placed.side_y, extend_dir_x))

    return objects, feeder_jobs, extra_wanted, touched_avoid
