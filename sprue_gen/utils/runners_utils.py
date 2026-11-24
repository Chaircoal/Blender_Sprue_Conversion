#  RUNNERS
# Step 6 of the build: the round bars that carry resin from the injection
# sprue to the gates (trunks, wall links and feeders).

import math

import bmesh
import bpy
from mathutils import Vector


# Number of sides on the round runner and frame bars (16 reads as round)
RUNNER_SEGMENTS = 16


def add_round_bar(bm, p1, p2, radius, segments=RUNNER_SEGMENTS):
    """
    Add a straight round bar (a cylinder with flat end caps) to bm, running
    from p1 to p2. p1 and p2 are the centres of the two end caps, in world space.
    """
    direction = p2 - p1
    if direction.length < 0.001:
        return
    dir_norm = direction.normalized()

    # Build a pair of axes perpendicular to the bar so we can fan out the ring of verts
    if abs(dir_norm.x) < 0.9:
        arbitrary = Vector((1.0, 0.0, 0.0))
    else:
        arbitrary = Vector((0.0, 1.0, 0.0))
    perp1 = dir_norm.cross(arbitrary).normalized()
    perp2 = dir_norm.cross(perp1).normalized()

    start_ring = []
    end_ring = []
    for i in range(segments):
        angle = 2.0 * math.pi * i / segments
        offset = perp1 * (radius * math.cos(angle)) + perp2 * (radius * math.sin(angle))
        start_ring.append(bm.verts.new(p1 + offset))
        end_ring.append(bm.verts.new(p2 + offset))

    # Side faces (winding so normals face outward)
    for i in range(segments):
        ni = (i + 1) % segments
        bm.faces.new([start_ring[i], start_ring[ni], end_ring[ni], end_ring[i]])

    # End caps
    bm.faces.new(list(reversed(start_ring)))
    bm.faces.new(end_ring)


def add_runner_bar(collection, p1, p2, diameter, name, segments=RUNNER_SEGMENTS):
    """
    Build a straight round runner bar between p1 and p2 and link it into the
    collection as a new object. p1/p2 are the centres of the bar's two ends,
    so the bar's axis runs through them (gates start on this axis at Z = 0).
    Returns the new object, or None if p1/p2 are too close.
    """
    if (p2 - p1).length < 0.001:
        return None

    bm = bmesh.new()
    add_round_bar(bm, p1, p2, diameter / 2.0, segments)
    bm.normal_update()

    mesh = bpy.data.meshes.new(name + "_mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    bar_obj = bpy.data.objects.new(name, mesh)
    bar_obj.location = (0.0, 0.0, 0.0)
    collection.objects.link(bar_obj)
    return bar_obj


def find_wall_for_gate(
    gate_base,
    direction_x,
    wall_faces_x,
    max_distance,
    placed_bounds,
    half_width,
    clearance,
):
    """
    Gates run along X. Look from gate_base in direction_x (+1 or -1) for a wall
    (the Y trunk or the outer frame) that the gate could run straight into
    instead of getting its own feeder.

    wall_faces_x   - X positions of every face that counts as a wall
    max_distance   - walls further away than this are ignored
    placed_bounds  - (x_min, x_max, y_min, y_max) of every placed part
    half_width     - half the width of the bar that would be built
    clearance      - extra space to keep between the bar and any part

    Returns the X of the wall face to run into, or None if no wall is close
    enough or a part is in the way.
    """
    # Find the nearest wall in the direction we are travelling
    nearest_wall_x = None
    nearest_distance = None
    for wall_x in wall_faces_x:
        distance = (wall_x - gate_base.x) * direction_x
        if distance <= 0:
            continue  # this wall is behind us
        if nearest_distance is None or distance < nearest_distance:
            nearest_distance = distance
            nearest_wall_x = wall_x

    if nearest_wall_x is None:
        return None
    if nearest_distance > max_distance:
        return None

    # Make sure no part is in the strip between the gate base and that wall
    strip_x_min = min(gate_base.x, nearest_wall_x)
    strip_x_max = max(gate_base.x, nearest_wall_x)
    strip_y_min = gate_base.y - half_width - clearance
    strip_y_max = gate_base.y + half_width + clearance

    for part_x_min, part_x_max, part_y_min, part_y_max in placed_bounds:
        overlaps_x = part_x_max > strip_x_min and part_x_min < strip_x_max
        overlaps_y = part_y_max > strip_y_min and part_y_min < strip_y_max
        if overlaps_x and overlaps_y:
            return None

    return nearest_wall_x


def find_feeder_end(x, start_y, direction, end_y, placed_bounds, half_width, clearance):
    """
    Walk along Y from start_y toward end_y and return where a feeder should stop.
    direction is +1 (toward higher Y) or -1 (toward lower Y).
    The feeder normally goes all the way to end_y, but stops 'clearance' short
    of any part whose bounding box overlaps the feeder's column.
    """
    stop_y = end_y

    for part_x_min, part_x_max, part_y_min, part_y_max in placed_bounds:
        # Skip parts that are completely to the left or completely to the right
        # of the feeder's column. Anything else overlaps the column.
        part_is_left_of_feeder = part_x_max <= x - half_width
        part_is_right_of_feeder = part_x_min >= x + half_width
        if part_is_left_of_feeder or part_is_right_of_feeder:
            continue

        if direction > 0:
            # Part is ahead of us if its near edge is above the start
            if part_y_min > start_y:
                stop_y = min(stop_y, part_y_min - clearance)
        else:
            # Part is ahead of us if its near edge is below the start
            if part_y_max < start_y:
                stop_y = max(stop_y, part_y_max + clearance)

    # If the blocker is so close that we would go backwards, don't extend at all
    if direction * (stop_y - start_y) < 0:
        return start_y

    return stop_y


#  BUILDING THE RUNNERS
# Two trunks cross at the injection point. Gates near a wall (the Y trunk or
# the frame) get a short link bar into it, every other gate gets a feeder that
# runs along Y from the X trunk out to the frame.


def add_trunks(collection, outer, config):
    """
    The Y trunk down the middle (between the left and right quadrants) and the
    X trunk across it (between the top and bottom quadrants), each running
    from frame bar to frame bar. outer is the frame's centre-line Bounds.
    Returns the new objects.
    """
    trunks = []

    y_trunk = add_runner_bar(
        collection,
        Vector((0.0, outer.y_min, 0.0)),
        Vector((0.0, outer.y_max, 0.0)),
        config.runner_diameter,
        "_runner_trunk_y",
    )
    if y_trunk:
        trunks.append(y_trunk)

    x_trunk = add_runner_bar(
        collection,
        Vector((outer.x_min, 0.0, 0.0)),
        Vector((outer.x_max, 0.0, 0.0)),
        config.runner_diameter,
        "_runner_trunk_x",
    )
    if x_trunk:
        trunks.append(x_trunk)

    return trunks


def add_gate_links(collection, feeder_jobs, inner, placed_bounds, config):
    """
    Gates that are close to the Y trunk or the outer frame don't need their
    own feeder. Instead a short bar links the gate straight to that wall.

    feeder_jobs is [(gate_base, side_y, extend_dir_x), ...] for every gate,
    inner is the inside edge of the frame (Bounds).

    Returns (link objects, feeders_needed) where feeders_needed is
    [(gate_base, side_y), ...] for every gate that still needs a feeder.
    """
    runner_diameter = config.runner_diameter

    # X positions of the faces a gate (which runs along X) could run into:
    # both faces of the Y trunk, and the inner faces of the left/right frame bars
    wall_faces_x = [-runner_diameter / 2, runner_diameter / 2, inner.x_min, inner.x_max]

    links = []
    feeders_needed = []
    for gate_base, side_y, extend_dir_x in feeder_jobs:
        wall_x = find_wall_for_gate(
            gate_base,
            extend_dir_x,
            wall_faces_x,
            config.gate_extend_max_distance,
            placed_bounds,
            runner_diameter / 4,
            config.feeder_clearance,
        )

        if wall_x is None:
            # Nothing close enough (or a part is in the way), so this gate needs a feeder
            feeders_needed.append((gate_base, side_y))
            continue

        # The bar goes a little way into the wall so the two meshes overlap
        wall_end_x = wall_x + extend_dir_x * config.gate_extend_overlap
        gate_end_x = gate_base.x - extend_dir_x * (runner_diameter / 4)

        link_obj = add_runner_bar(
            collection,
            Vector((wall_end_x, gate_base.y, 0.0)),
            Vector((gate_end_x, gate_base.y, 0.0)),
            runner_diameter / 2,
            f"_runner_link_{len(links):02d}",
        )
        if link_obj:
            links.append(link_obj)

    return links, feeders_needed


def add_feeders(collection, feeders_needed, outer, placed_bounds, config):
    """
    One bar per remaining gate, from the X trunk out to the frame, passing
    through the gate base and stopping short of any part in the way.
    feeders_needed is [(gate_base, side_y), ...], outer is the frame's
    centre-line Bounds. Returns the new objects.
    """
    runner_diameter = config.runner_diameter

    # Two gates can share one feeder (a part's far gate and the next part's
    # near gate sit in the same gap), so only keep one job per X position
    # and side, otherwise we would build two bars on top of each other
    unique_feeder_jobs = []
    seen_feeders = set()
    for gate_base, side_y in feeders_needed:
        key = (round(gate_base.x, 2), side_y)
        if key in seen_feeders:
            continue
        seen_feeders.add(key)
        unique_feeder_jobs.append((gate_base, side_y))

    feeders = []
    for feeder_num, (gate_base, side_y) in enumerate(unique_feeder_jobs):
        feeder_x = gate_base.x
        start_y = gate_base.y

        # The outer frame edge on this part's side
        if side_y > 0:
            outer_limit = outer.y_max
        else:
            outer_limit = outer.y_min

        # Outward end (toward the frame)
        outer_end_y = find_feeder_end(
            feeder_x,
            start_y,
            side_y,
            outer_limit,
            placed_bounds,
            runner_diameter / 2,
            config.feeder_clearance,
        )

        # inner end (toward the x trunk at y = 0)
        centre_end_y = find_feeder_end(
            feeder_x,
            start_y,
            -side_y,
            0.0,
            placed_bounds,
            runner_diameter / 2,
            config.feeder_clearance,
        )

        feeder_obj = add_runner_bar(
            collection,
            Vector((feeder_x, centre_end_y, 0.0)),
            Vector((feeder_x, outer_end_y, 0.0)),
            runner_diameter / 2,
            f"_runner_feeder_{feeder_num:02d}",
        )
        if feeder_obj:
            feeders.append(feeder_obj)

    return feeders
