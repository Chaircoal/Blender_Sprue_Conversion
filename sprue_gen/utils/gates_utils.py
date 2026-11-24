#  GATES
# Step 4 of the build. Picks where each gate lands on a part and builds
# the gate cylinders.

import itertools
import math
from dataclasses import dataclass

import bmesh
from mathutils import Vector

from ... import mesh_utils
from ...priority_brush.utils import find_painted_clusters, get_painted_faces
from .common_utils import GATE_MAX_FACING_ANGLE_DEG, debug
from .runners_utils import add_runner_bar


def add_gate_cylinder(collection, base_point, tip_point, diameter, name, embed=0.0):
    """
    Build an 8-sided gate cylinder from base_point to tip_point and add it to
    collection. base_point is in the gap beside the part. tip_point is on the
    part's surface. Both are in world space.
    embed moves the tip this many mm further along the gate, so the gate sinks
    slightly into the part.
    Returns the new object, or None if the two points are too close together.
    """
    direction = tip_point - base_point
    if direction.length < 0.001:
        return None

    tip_point = tip_point + direction.normalized() * embed
    return add_runner_bar(collection, base_point, tip_point, diameter, name, segments=8)


# GATE FIT
# Test rays around the edge of a gate's end. One more goes through the middle.
GATE_FIT_RIM_SAMPLES = 8


def faces_gate(normal, gate_direction, max_angle_deg=GATE_MAX_FACING_ANGLE_DEG):
    """
    True if a surface with this normal faces the end of a gate running in
    gate_direction. The normal must point back along the gate, within
    max_angle_deg. Both vectors must be in the same space.
    """
    return -normal.dot(gate_direction) >= math.cos(math.radians(max_angle_deg))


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
    Test how well the flat end of a gate from base to tip sits on the part.
    Returns (fit, avoid_hits).

    fit is how much of the gate's end sits on the part, from 0.0 to 1.0.
    1.0 means all of it sits on flat surface. 0.5 means half of it hangs over
    an edge or a step. 0.0 means the gate misses the part.

    avoid_hits is how many test rays hit a face in avoid_faces. Any hit means
    the gate touches an area painted "avoid", so use it only as a last resort.

    One ray goes through the middle of the gate's end, and
    GATE_FIT_RIM_SAMPLES rays go around its edge. Each ray starts at base and
    runs parallel to the gate. A ray passes if both of these are true:
      1. It hits the part at about the depth of the tip, within
         depth_tolerance mm. A hit that comes too soon means something blocks
         the path or the surface steps up. A hit that comes too late, or no
         hit at all, means the surface drops away.
      2. The surface it hits faces the gate's end, within max_angle_deg. This
         rules out steep slopes, the sides of things and the inside of the part.

    base and tip are in world space. The part must already be placed, and
    context.view_layer.update() must have run so obj.matrix_world is current.
    """
    gate_vector = tip - base
    gate_length = gate_vector.length
    if gate_length < 1e-6:
        return 0.0, 0
    direction = gate_vector.normalized()

    # Two directions at right angles to the gate, for placing the edge rays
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

        # Look only a little past the tip. A deeper hit means the surface drops away.
        hit, hit_location, hit_normal, hit_index = obj.ray_cast(
            origin_local, direction_local, distance=gate_length + depth_tolerance
        )
        if not hit:
            continue

        # Count avoid hits at any depth. An early hit means the gate runs into avoid.
        if hit_index in avoid_faces:
            avoid_hits += 1

        hit_distance = (hit_location - origin_local).length
        if abs(hit_distance - gate_length) > depth_tolerance:
            continue

        # Back faces fail, because their normal points along the gate
        if not faces_gate(hit_normal.normalized(), direction_local, max_angle_deg):
            continue

        passed += 1

    return passed / len(offsets), avoid_hits


def gate_fit_at(obj, base_x, tip, radius, avoid_faces=frozenset()):
    """
    Run gate_cap_hits for a gate from its usual start point to tip.
    Gates start at X = base_x and Z = 0, level with the tip in Y.
    Returns (fit, avoid_hits).
    """
    base = Vector((base_x, tip.y, 0.0))
    return gate_cap_hits(obj, base, tip, radius, avoid_faces=avoid_faces)


def gate_rank(fit, avoid_hits, quality=None):
    """
    Sort key for a gate tested with gate_cap_hits. A lower key is better.
    Gates fall into four groups, best first:
      0. Clean (touches no avoid face) and fits well. Highest quality first.
         A gate is only in this group if the caller gives it a quality.
      1. Clean. Best fit first.
      2. Touches avoid. Fewest avoid hits first, then best fit.
      3. Misses the part (fit 0), so it is no use. Clean first, then fewest
         avoid hits.
    """
    if fit <= 0.0:
        return (3, avoid_hits, 0.0)
    if avoid_hits:
        return (2, avoid_hits, -fit)
    if quality is not None:
        return (0, -quality, 0.0)
    return (1, -fit, 0.0)


#  GATE TIP SEARCH

EXTRA_GATE_MAX_TRIES = 120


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
    Find the best face in painted_faces to put the end of a gate on.
    painted_faces is a list of (weight, centre_world, normal_world), with
    avoid faces already left out. base_x is where the gate starts.
    Returns (tip, fit, avoid_hits), or (None, 0.0, 0) if no face could be tested.
    """
    # Painted areas can have thousands of faces, so test an evenly spread sample
    candidates = painted_faces
    if len(candidates) > max_candidates:
        candidates = candidates[:: len(candidates) // max_candidates]

    # Split the faces by whether they point back at the gate
    facing = []  # (centre, quality)
    not_facing = []  # (centre, None)
    for weight, centre, normal in candidates:
        # Skip faces that need a gate steeper than max_slope (gates start at Z = 0)
        horizontal = abs(centre.x - base_x)
        if horizontal < 1e-6:
            continue
        slope = abs(centre.z) / horizontal
        if slope > max_slope:
            continue

        # A face that doesn't point back at the gate can only be reached
        # through the part
        gate_direction = (centre - Vector((base_x, centre.y, 0.0))).normalized()
        if faces_gate(normal, gate_direction):
            # Stronger paint is better. Flatter gates get a small bonus.
            facing.append((centre, weight - 0.25 * (slope / max_slope)))
        else:
            not_facing.append((centre, None))

    # Test the faces which point at the gate.
    # If there are none, test the rest so the part still gets a gate.
    best = None  # (rank, tip, fit, avoid_hits)
    for centre, quality in facing or not_facing:
        fit, avoid_hits = gate_fit_at(obj, base_x, centre, gate_radius, avoid_faces)

        if fit < min_fit or avoid_hits:
            quality = None

        rank = gate_rank(fit, avoid_hits, quality)
        if best is None or rank < best[0]:
            best = (rank, centre, fit, avoid_hits)

    if best is None:
        debug("gate tip search:", len(candidates), "candidate faces, none usable")
        return None, 0.0, 0

    _rank, tip, fit, avoid_hits = best
    debug(
        f"gate tip search: {len(candidates)} candidate faces, {len(facing)} facing "
        f"the gate, best fit = {fit:.2f}, avoid hits = {avoid_hits}"
    )
    return tip, fit, avoid_hits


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
    Search the whole side of the part that faces toward_dir for a gate tip
    that stays off avoid_faces. Painted and unpainted faces are both searched.
    Used when the usual spot for gate 1 touches an avoid area.
    Returns (tip, fit, avoid_hits), like find_best_gate_tip.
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
    # Flip the score, so better faces get a higher weight
    candidates = [(-score, centre, normal) for score, _index, centre, normal in ranked]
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
    Score every face on obj that could take a gate from one side of the part.
    toward_dir is the direction that side faces, in world space.
    base_x is where gates on this side start. other_base_x is where gates on
    the other side start.
    Faces in avoid_faces are left out. So are faces that point the wrong way
    and faces that need a gate steeper than max_slope.

    Returns a list of (score, face_index, face_centre_world, face_normal_world),
    best first. A lower score is better.
    """
    side_to_side = base_x - other_base_x
    min_alignment = math.cos(math.radians(GATE_MAX_FACING_ANGLE_DEG))

    ranked = []
    for poly, centre_world, normal_world in mesh_utils.faces_world(obj):
        if poly.index in avoid_faces:
            continue

        # Skip faces that don't point out of this side. gate_cap_hits would reject them.
        alignment = normal_world.dot(toward_dir)
        if alignment < min_alignment:
            continue

        # Skip faces that need a gate steeper than max_slope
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

        # Lower is better. Flat faces far across the part, with gentle gates, win.
        score = (
            (0.20 * curvature)
            - (0.15 * alignment)
            - (0.45 * depth)
            + (0.20 * slope / max_slope)
        )
        ranked.append((score, poly.index, centre_world, normal_world))

    # face_index is unique, so ties never compare Vectors
    ranked.sort()
    return ranked


def is_too_close(point, taken_points, min_gap):
    """True if point is closer than min_gap to any gate tip already placed."""
    return any((point - taken).length < min_gap for taken in taken_points)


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
    True if a gate tip already placed sits on this painted region.
    Gate tips are always at the centre of a painted face. So a region has a
    gate when one of its face centres is at a tip, within tolerance.
    """
    return any(
        (centre - tip).length < tolerance
        for _weight, centre, _normal in region
        for tip in taken_tips
    )


def find_extra_gates(
    placed, first_tip, count, near_base_x, far_base_x, avoid_faces, config
):
    """
    Pick up to count extra gate tips for a placed part whose gate 1 ends at
    first_tip. near_base_x and far_base_x are where gates on each side start.
    Returns a list of (tip, side, touches_avoid). side is +1 for a gate from
    the near side and -1 for one from the far side.
    """
    obj = placed.obj
    # Closest two gates on the part may be
    min_gap = config.min_gate_gap_ratio * placed.size.length
    # Every gate tip so far. The searches below read it as it grows.
    taken = [first_tip]
    picked = []  # (tip, side, touches_avoid)
    backups = []  # (rank, fit, avoid_hits, tip, side) of spots kept for later

    debug(
        f"extra gates for '{obj.name}': want {count}, gate spacing {min_gap:.1f} mm "
        f"({config.min_painted_gate_gap:.1f} mm for new painted regions)"
    )

    # Painted regions first, because the user asked for gates there. Then anywhere.
    spots = itertools.chain(
        painted_region_spots(obj, near_base_x, taken, min_gap, avoid_faces, config),
        side_spots(
            obj,
            placed.face_dir,
            near_base_x,
            far_base_x,
            taken,
            min_gap,
            avoid_faces,
            config,
        ),
    )
    for tip, side, fit, avoid_hits in spots:
        # Too little of the gate's end sits on the part
        if fit < config.fallback_gate_fit:
            continue
        # Not good enough yet. Keep it in case there aren't enough good gates.
        if fit < config.min_gate_fit or avoid_hits:
            backups.append((gate_rank(fit, avoid_hits), fit, avoid_hits, tip, side))
            continue
        picked.append((tip, side, False))
        taken.append(tip)
        if len(picked) >= count:
            break

    # Fill any gaps with the best backups. They go in gate_rank order, so
    # backups that touch avoid come last.
    backups.sort(key=lambda backup: backup[0])
    for _rank, fit, avoid_hits, tip, side in backups:
        if len(picked) >= count:
            break
        if is_too_close(tip, taken, min_gap):
            continue
        debug(f"using a backup gate, fit = {fit:.2f}, avoid hits = {avoid_hits}")
        picked.append((tip, side, avoid_hits > 0))
        taken.append(tip)

    debug(f"extra gates for '{obj.name}': placed {len(picked)} of {count}")
    return picked


def painted_region_spots(obj, base_x, taken, min_gap, avoid_faces, config):
    """
    For find_extra_gates. Yield (tip, side, fit, avoid_hits) for the best
    near-side spot in each painted region, keeping clear of the tips in taken.
    """
    painted_regions = find_painted_clusters(obj, config.min_weight, avoid_faces)
    debug(len(painted_regions), "painted region(s) found")

    # Regions with no gate go first. Each group stays strongest paint first.
    regions_to_try = sorted(
        ((region_has_gate(region, taken), region) for region in painted_regions),
        key=lambda entry: entry[0],
    )

    for region_number, (has_gate, region) in enumerate(regions_to_try, start=1):
        # Leave out faces that are too close to a gate we already have.
        # A region with no gate yet may have its gate closer to the others.
        gap = min_gap if has_gate else config.min_painted_gate_gap
        usable_faces = [
            face for face in region if not is_too_close(face[1], taken, gap)
        ]

        description = "already has a gate" if has_gate else "no gate yet"
        debug(
            f"painted region {region_number} ({description}): {len(region)} faces, "
            f"{len(usable_faces)} at least {gap:.1f} mm from existing gates"
        )
        if not usable_faces:
            continue

        tip, fit, avoid_hits = find_best_gate_tip(
            obj,
            base_x,
            usable_faces,
            config.gate_radius,
            config.min_gate_fit,
            config.max_gate_slope,
            avoid_faces=avoid_faces,
        )
        if tip is not None:
            yield tip, +1, fit, avoid_hits


def side_spots(
    obj, near_dir, near_base_x, far_base_x, taken, min_gap, avoid_faces, config
):
    """
    For find_extra_gates. Yield (tip, side, fit, avoid_hits) for spots anywhere
    on the part, far side first, best ranked faces first, keeping clear of the
    tips in taken. Faces painted "avoid" are never tried.
    """
    curvatures = get_face_curvatures(obj)
    near_dir = near_dir.normalized()

    # Only test one face per patch of surface this big
    test_spacing = config.gate_radius * 6.0

    for side in (-1, +1):
        if side > 0:
            base_x, other_base_x = near_base_x, far_base_x
        else:
            base_x, other_base_x = far_base_x, near_base_x

        ranked = rank_gate_faces(
            obj,
            curvatures,
            near_dir * side,
            base_x,
            other_base_x,
            config.max_gate_slope,
            avoid_faces=avoid_faces,
        )

        best_fit_seen = 0.0
        tested_patches = set()
        for _score, _poly_index, centre, _normal in ranked:
            if len(tested_patches) >= EXTRA_GATE_MAX_TRIES:
                break
            if is_too_close(centre, taken, min_gap):
                continue

            # Neighbouring faces give the same result, so test one per patch
            patch = tuple(int(coord // test_spacing) for coord in centre)
            if patch in tested_patches:
                continue
            tested_patches.add(patch)

            fit, avoid_hits = gate_fit_at(
                obj, base_x, centre, config.gate_radius, avoid_faces
            )
            best_fit_seen = max(best_fit_seen, fit)
            yield centre, side, fit, avoid_hits

        side_name = "far" if side < 0 else "near"
        debug(
            f"{side_name} side: {len(ranked)} faces could face the gate, "
            f"{len(tested_patches)} patches tested, best fit = {best_fit_seen:.2f}"
        )


#  GATING A PLACED PART
# Gate 1 comes from the near side, which faces the injection point.
# Bigger parts get one extra gate per gate_volume_step of volume.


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
    Build every gate for a placed part (a layout_utils.PlacedPart).
    Gate 1 comes from the near side. Then come any extra gates the part's
    volume calls for. Returns a PartGates.
    """
    part_obj = placed.obj
    face_dir = placed.face_dir

    # Gates start in the gap just outside the near or far edge
    near_base_x = placed.near_edge_x + face_dir.x * config.gate_length
    far_base_x = placed.far_edge_x - face_dir.x * config.gate_length

    first_tip, first_fit, first_avoid = pick_first_gate_tip(
        placed, near_base_x, far_base_x, avoid_faces, config
    )

    extra_wanted = int(volume // config.gate_volume_step)
    extra_wanted = min(extra_wanted, config.max_gates_per_part - 1)
    extra_gates = []
    if extra_wanted > 0:
        extra_gates = find_extra_gates(
            placed,
            first_tip,
            extra_wanted,
            near_base_x,
            far_base_x,
            avoid_faces,
            config,
        )

    # (tip, side, touches_avoid) for every gate, gate 1 first
    all_gates = [(first_tip, +1, first_avoid)] + extra_gates

    objects = []
    feeder_jobs = []
    for gate_number, (tip, side, _touches_avoid) in enumerate(all_gates, start=1):
        base_x = near_base_x if side > 0 else far_base_x
        base = Vector((base_x, tip.y, 0.0))
        name = f"_gate_{part_obj.name}"
        if gate_number > 1:
            name += f"_{gate_number}"

        gate_obj = add_gate_cylinder(
            context.collection,
            base,
            tip,
            config.gate_diameter,
            name,
            embed=config.gate_embed_depth,
        )
        if gate_obj:
            objects.append(gate_obj)

        # Connect the gate to the runners, heading out from its side of the part
        feeder_jobs.append((base, placed.side_y, face_dir.x * side))

    return PartGates(
        objects=objects,
        feeder_jobs=feeder_jobs,
        first_fit=first_fit,
        first_fit_ok=first_fit >= config.min_gate_fit,
        touched_avoid=any(touches for _tip, _side, touches in all_gates),
        extra_wanted=extra_wanted,
        extra_placed=len(extra_gates),
    )


def pick_first_gate_tip(placed, near_base_x, far_base_x, avoid_faces, config):
    """
    Find where gate 1 lands. It runs from near_base_x to the best painted spot.
    If no painted face works, it goes to the average painted point instead.
    If that spot touches avoid, the whole near side is searched for a better one.
    Returns (tip, fit, touched_avoid).
    """
    part_obj = placed.obj

    tip = None
    if placed.has_priority:
        # Search the painted faces for a spot where the gate sits flat
        painted_faces = get_painted_faces(part_obj, config.min_weight, avoid_faces)
        tip, fit, avoid_hits = find_best_gate_tip(
            part_obj,
            near_base_x,
            painted_faces,
            config.gate_radius,
            config.min_gate_fit,
            config.max_gate_slope,
            avoid_faces=avoid_faces,
        )

    if tip is None:
        # Fall back to the average painted point. It can end up inside the part.
        tip = placed.painted_point + part_obj.location
        fit, avoid_hits = gate_fit_at(
            part_obj, near_base_x, tip, config.gate_radius, avoid_faces
        )

    if avoid_hits > 0:
        # The spot touches avoid, so search the whole near side for a better one
        alt_tip, alt_fit, alt_hits = find_clean_gate_tip(
            part_obj,
            placed.face_dir,
            near_base_x,
            far_base_x,
            config.gate_radius,
            config.min_gate_fit,
            config.max_gate_slope,
            avoid_faces,
        )
        if alt_tip is not None and gate_rank(alt_fit, alt_hits) < gate_rank(
            fit, avoid_hits
        ):
            tip, fit, avoid_hits = alt_tip, alt_fit, alt_hits
        debug(f"part '{part_obj.name}': gate 1 moved off avoid area: {avoid_hits == 0}")
    debug(f"part '{part_obj.name}': gate 1 fit = {fit:.2f}")

    return tip, fit, avoid_hits > 0
