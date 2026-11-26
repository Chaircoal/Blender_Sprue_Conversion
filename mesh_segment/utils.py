import bmesh
import bpy
import numpy as np
from maxflow import Graph
from pymeshlab import Mesh, MeshSet
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from sklearn.mixture import GaussianMixture

from ..mesh_utils import (
    get_edge_verts,
    get_face_verts,
    get_selected_vertices,
    get_v_coords,
)
from . import exceptions

NUM_BG_SAMPLES = 1000
EPSILON = 1e-6  # prevent invalid math ops like doing log(0)
K = 1e12  # "sufficiently large" constant to prevent seed verts from being labelled bg

# Segmented part colours
# Kelly's colours of maximum contrast, ordered so adjacent colours will contrast
BODY_COLOUR = (1.0, 1.0, 1.0, 1.0)
PART_PALETTE = (
    (0.8963, 0.5457, 0.0000, 1.0),  # F3C300 yellow
    (0.2423, 0.0931, 0.2874, 1.0),  # 875692 purple
    (0.8963, 0.2307, 0.0000, 1.0),  # F38400 orange
    (0.3564, 0.5906, 0.8796, 1.0),  # A1CAF1 light blue
    (0.5149, 0.0000, 0.0319, 1.0),  # BE0032 red
    (0.5395, 0.4452, 0.2159, 1.0),  # C2B280 buff
    (0.0000, 0.2462, 0.0931, 1.0),  # 008856 green
    (0.7913, 0.2747, 0.4125, 1.0),  # E68FAC pink
    (0.0000, 0.1356, 0.3763, 1.0),  # 0067A5 blue
    (0.9473, 0.2918, 0.1912, 1.0),  # F99379 pink-orange
    (0.1170, 0.0762, 0.3095, 1.0),  # 604E97 violet
    (0.4508, 0.0578, 0.1500, 1.0),  # B3446C raspberry
)


def get_sdf(mesh: bpy.types.Mesh) -> list:
    """
    Returns the Shape Diameter Function (SDF) of a mesh's vertices using PyMeshLab.

    The SDF measures the neighbourhood diameter of an object at a given point (vertices here).

    References:
    Shapira, L., Shamir, A. & Cohen-Or, D. Consistent mesh partitioning and skeletonisation using the shape diameter function. Visual Comput 24, 249–259 (2008). https://doi.org/10.1007/s00371-007-0197-5
    """
    mesh.calc_loop_triangles()
    if len(mesh.polygons) != len(mesh.loop_triangles):
        raise exceptions.MeshNotTriangulatedError()

    v_coords = get_v_coords(mesh)
    face_verts = get_face_verts(mesh)

    m = Mesh(v_coords, face_verts)
    ms = MeshSet()
    ms.add_mesh(m, "sdf_mesh")

    ms.compute_scalar_by_shape_diameter_function_per_vertex(rays=30, cone_amplitude=60)

    m = ms.current_mesh()
    sdf_values = m.vertex_scalar_array()

    valid = np.isfinite(sdf_values)

    if not valid.any():
        raise exceptions.InvalidSDFValuesError()

    if not valid.all():
        sdf_values = _fill_invalid_sdf(sdf_values, valid, mesh)

    return sdf_values.tolist()


def _fill_invalid_sdf(
    values: np.ndarray, valid: np.ndarray, mesh: bpy.types.Mesh, max_passes: int = 10
) -> np.ndarray:
    """Replace invalid entries with the mean of valid neighbours (propagating
    inwards over several passes), then the global median for any leftovers."""
    # Vertex adjacency from edges
    neighbours = [[] for _ in range(len(mesh.vertices))]
    for e in mesh.edges:
        a, b = e.vertices
        neighbours[a].append(b)
        neighbours[b].append(a)

    values = values.copy()
    valid = valid.copy()

    for _ in range(max_passes):
        bad = np.flatnonzero(~valid)
        if bad.size == 0:
            break

        updates = {}
        for i in bad:
            nbr_vals = [values[j] for j in neighbours[i] if valid[j]]
            if nbr_vals:
                updates[i] = np.mean(nbr_vals)

        if not updates:
            break  # remaining bad vertices are isolated from any valid ones

        # Apply after the pass so fills within one pass don't depend on each other
        for i, v in updates.items():
            values[i] = v
            valid[i] = True

    # Isolated vertices / disconnected islands with no valid neighbours
    if not valid.all():
        values[~valid] = np.median(values[valid])

    return values


def get_vertex_labels(
    mesh: bpy.types.Mesh,
    sdf_array: np.ndarray,
    lambda_weight: int,
    beta: float,
) -> np.ndarray:
    """
    Labels vertices of a mesh as either foreground (1) or background (0) using the selected vertices
    as seeds.

    References:
    Fan, L., Lic, L. and Liu, K. (2011), Paint Mesh Cutting. Computer Graphics Forum, 30: 603-612. https://doi.org/10.1111/j.1467-8659.2011.01895.x

    """
    if len(mesh.polygons) != len(mesh.loop_triangles):
        raise exceptions.MeshNotTriangulatedError()

    selected = get_selected_vertices(mesh)

    fg_indices = np.flatnonzero(selected)
    bg_indices = np.flatnonzero(~selected)

    # Number of samples for each GMM must be >= number of componenets
    if len(fg_indices) < 2:  # fg GMM has 2 components
        raise exceptions.TooFewVerticesSelectedError(min_selected=2)

    if len(bg_indices) < 4:  # bg GMM has 4 components
        raise exceptions.TooManyVerticesSelectedError(min_unselected=4)

    num_bg_samples = min(NUM_BG_SAMPLES, len(bg_indices))
    bg_sample_indices = np.random.choice(bg_indices, size=num_bg_samples, replace=False)

    # Get SDF values for samples and reshape to column vector (necessary for GMM)
    fg_samples = np.reshape(sdf_array[fg_indices], (-1, 1))
    bg_samples = np.reshape(sdf_array[bg_sample_indices], shape=(-1, 1))

    gmm_fg: GaussianMixture = GaussianMixture(n_components=2, random_state=0)
    gmm_fg.fit(fg_samples)

    gmm_bg = GaussianMixture(n_components=4, random_state=0)
    gmm_bg.fit(bg_samples)

    sdf_array = np.reshape(sdf_array, shape=(-1, 1))

    vertex_labels = _energy_minimization(
        mesh,
        sdf_array,
        fg_indices,
        gmm_bg,
        gmm_fg,
        lambda_weight=lambda_weight,
        beta=beta,
    )

    vertex_labels = _keep_best_group(mesh, vertex_labels, selected)

    return vertex_labels


def _calculate_data_term(gmm_bg, samples, gmm_fg, fg_indices):
    """
    Data term equation from Paint Mesh Cutting paper.

    References:
    Fan, L., Lic, L. and Liu, K. (2011), Paint Mesh Cutting. Computer Graphics Forum, 30: 603-612. https://doi.org/10.1111/j.1467-8659.2011.01895.x
    """
    L_b_v = -gmm_bg.score_samples(samples)
    L_f_v = -gmm_fg.score_samples(samples)

    if fg_indices.size > 0:
        L_b_v[fg_indices] = K
        L_f_v[fg_indices] = 0.0

    return L_b_v, L_f_v


def _calculate_smoothness_term(mesh, num_edges, num_verts, beta, lambda_weight):
    """
    Smoothness term equation from Paint Mesh Cutting paper.

    References:
    Fan, L., Lic, L. and Liu, K. (2011), Paint Mesh Cutting. Computer Graphics Forum, 30: 603-612. https://doi.org/10.1111/j.1467-8659.2011.01895.x
    """
    v_coords = get_v_coords(mesh)

    # Calculate geodesic distance
    edge_verts = get_edge_verts(num_edges, mesh)

    v_idx = edge_verts[:, 0]
    u_idx = edge_verts[:, 1]

    edge_lengths = np.linalg.norm(v_coords[v_idx] - v_coords[u_idx], axis=1)
    e_min, e_max = np.min(edge_lengths), np.max(edge_lengths)
    g_vu = (edge_lengths - e_min) / (
        (e_max - e_min) if (e_max - e_min) > 0 else 1e-8
    )  # geodesic distance

    # Calculate normal variation
    v_normals = np.zeros(num_verts * 3, dtype=np.float64)
    mesh.vertices.foreach_get("normal", v_normals)
    v_normals = v_normals.reshape(-1, 3)

    dot_products = np.clip(
        np.sum(v_normals[v_idx] * v_normals[u_idx], axis=1), -1.0, 1.0
    )
    n_vu = (1.0 - dot_products) / 2.0  # normal variation

    # Calculate smoothness term
    smooth = (1.0 - beta) * n_vu + beta * g_vu
    weighted_smooth = (lambda_weight * -np.log(smooth + EPSILON)).astype(float)

    return v_idx, u_idx, weighted_smooth


def _energy_minimization(
    mesh: bpy.types.Mesh,
    samples: np.ndarray,
    fg_indices: np.ndarray,
    gmm_bg: GaussianMixture,
    gmm_fg: GaussianMixture,
    lambda_weight: int = 100,
    beta=0.05,
) -> np.ndarray:
    """
    Segments the mesh by minimizing an energy function using graph cuts.

    The energy combines data terms from foreground/background GMMs with
    smoothness terms based on geodesic distance and normal variation.

    References:
    Fan, L., Lic, L. and Liu, K. (2011), Paint Mesh Cutting. Computer Graphics Forum, 30: 603-612. https://doi.org/10.1111/j.1467-8659.2011.01895.x
    """
    num_verts = len(samples)
    num_edges = len(mesh.edges)

    g = Graph[float]()
    nodes = g.add_nodes(num_verts)

    # Penalty for assigning label to a vertex
    L_b_v, L_f_v = _calculate_data_term(gmm_bg, samples, gmm_fg, fg_indices)
    g.add_grid_tedges(nodes, L_b_v, L_f_v)

    # Penalty for assigning different labels to adjacent vertices
    v_idx, u_idx, weighted_smooth = _calculate_smoothness_term(
        mesh, num_edges, num_verts, beta, lambda_weight
    )

    # Populate the graph
    add_edge = g.add_edge
    for i in range(num_edges):
        add_edge(v_idx[i], u_idx[i], weighted_smooth[i], weighted_smooth[i])

    g.maxflow()
    # Flip labels so foreground == 1 and background == 0
    labels = ~g.get_grid_segments(nodes).astype(bool)

    return labels


def _keep_best_group(mesh, labels, selected):
    """
    Keeps only the connected group of labelled vertices that contains the
    most selected vertices. Ties are broken by group size.
    """
    n = len(mesh.vertices)
    labelled = labels == 1
    if not labelled.any():
        return labels.copy()

    edges = np.empty(len(mesh.edges) * 2, dtype=np.int64)
    mesh.edges.foreach_get("vertices", edges)
    edges = edges.reshape(-1, 2)

    # Only edges with both ends labelled
    keep = labelled[edges[:, 0]] & labelled[edges[:, 1]]
    edges = edges[keep]

    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n))
    n_comp, comp = connected_components(graph, directed=False)

    # Per-group stats, counting labelled vertices only
    sizes = np.bincount(comp[labelled], minlength=n_comp)
    sel_counts = np.bincount(comp[labelled & selected], minlength=n_comp)

    # lexsort: last key is primary -> most selected first, then largest size
    best = np.lexsort((sizes, sel_counts))[-1]

    return ((comp == best) & labelled).astype(labels.dtype)


def get_or_create_material(name, color):
    """
    If material exists, returns it. Otherwise, creates the material and returns it.
    """
    mat: bpy.types.Material = bpy.data.materials.get(name)

    if mat is None:
        mat: bpy.types.Material = bpy.data.materials.new(name=name)
        mat.use_nodes = True
        mat.diffuse_color = color
        nodes = mat.node_tree.nodes
        principled = nodes.get("Principled BSDF")
        if principled:
            principled.inputs["Base Color"].default_value = color

    return mat


def assign_segment_materials(mesh: bpy.types.Mesh, vertex_labels, mat_fg, mat_bg):
    """
    Assigns foreground material to a face if all its vertices are labeled foreground.
    Otherwise, background material is assigned to the face.
    """
    # add materials to object if not present
    fg_idx = mesh.materials.find(mat_fg.name)
    bg_idx = mesh.materials.find(mat_bg.name)

    if fg_idx == -1:
        fg_idx = len(mesh.materials)
        mesh.materials.append(mat_fg)

    if bg_idx == -1:
        bg_idx = len(mesh.materials)
        mesh.materials.append(mat_bg)

    # assign to face verts
    face_verts = get_face_verts(mesh)
    face_labels: np.ndarray = vertex_labels[face_verts]

    is_fg = face_labels.all(axis=1)

    material_indices = np.where(is_fg, fg_idx, bg_idx).astype(np.int32)
    mesh.polygons.foreach_set("material_index", material_indices)
    mesh.update()


def get_colour_material(index: int) -> bpy.types.Material:
    """
    Returns the material for a part colour index. Index 0 is original body,
    and the other indices cycle through the palette.
    """
    if index == 0:
        return get_or_create_material("Sprue Colour 00", BODY_COLOUR)
    slot = (index - 1) % len(PART_PALETTE)
    return get_or_create_material(f"Sprue Colour {slot + 1:02d}", PART_PALETTE[slot])


def next_colour_index(scene: bpy.types.Scene, current: int) -> int:
    """
    Returns the next colour index after the highest one used by any object in the scene,
    skipping it if it would share a palette colour with the current index.
    """
    index = max((o.get("_sprue_colour", 0) for o in scene.objects), default=0) + 1
    if current and (index - current) % len(PART_PALETTE) == 0:
        index += 1
    return index


def fill_mesh(mesh: bpy.types.Mesh, use_beauty: bool = False):
    """
    Fills all boundary loops of a given mesh using triangle fill.
    """
    bm: bmesh.types.BMesh = bmesh.new()

    bm.from_mesh(mesh)

    boundary_edges: list[bmesh.types.BMEdge] = [
        e for e in bm.edges if len(e.link_faces) == 1
    ]
    if boundary_edges:
        bmesh.ops.triangle_fill(
            bm, edges=boundary_edges, use_beauty=use_beauty, use_dissolve=False
        )
        bm.to_mesh(mesh)

    bm.free()

    mesh.update()
