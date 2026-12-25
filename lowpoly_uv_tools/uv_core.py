# SPDX-License-Identifier: GPL-3.0-or-later
"""Bmesh helpers: no operators, no UI. Raise UVToolError for user-facing failures."""

import math
from collections import deque

import bpy
from mathutils import Vector

UV_EPS = 1e-5


class UVToolError(Exception):
    """An error whose message is shown to the user as-is."""


def tool_running():
    """True while a tool such as Move is being dragged in any window.

    Code that Blender runs on its own (drawing, property getters, timers) must not touch a mesh in
    Edit Mode then, not even to read it: bmesh.from_edit_mesh() makes Blender store the mesh's UVs
    somewhere else in memory, the tool keeps writing to the old place, and Blender crashes.
    """
    for window in bpy.context.window_manager.windows:
        for op in window.modal_operators:
            cls = getattr(bpy.types, op.bl_idname, None)
            # Add-on tools may run all day (e.g. a key display) and hold no such memory themselves.
            # Macros do: they wrap Blender's own tools.
            if (isinstance(cls, type) and issubclass(cls, bpy.types.Operator)
                    and "modal" in vars(cls)):
                continue
            return True
    return False


# ---------------------------------------------------------------------------
# Selection helpers (Blender 5.x has a UV selection separate from the mesh one)
# ---------------------------------------------------------------------------

def visible_faces(bm, sync):
    """Faces the UV editor shows: all unhidden faces in sync mode, else only mesh-selected ones."""
    if sync:
        return [f for f in bm.faces if not f.hide]
    return [f for f in bm.faces if f.select and not f.hide]


def uv_selected_faces(bm, sync):
    """Faces that count as selected in the UV editor."""
    faces = visible_faces(bm, sync)
    if sync and not bm.uv_select_sync_valid:
        return [f for f in faces if f.select]
    return [f for f in faces if f.uv_select]


def set_uv_selection(bm, faces, sync):
    """Make exactly `faces` selected, in a way UV operators (pack, follow quads) will see."""
    faces = set(faces)
    if sync:
        # Deselect first: deselecting a neighbour later would drop shared verts.
        # No vertex flush: in vertex mode it would grow into faces whose verts
        # all happen to be selected (e.g. the 6th side of a cube).
        for f in bm.faces:
            f.select_set(False)
        for f in faces:
            f.select_set(True)
    else:
        # Mesh selection decides what the UV editor shows; make sure the faces are shown.
        for f in faces:
            if not f.select:
                f.select_set(True)
    # Set the per-face UV flags directly: loops are per face, so this is exact.
    for f in visible_faces(bm, sync):
        state = f in faces
        f.uv_select_set(state)
        for loop in f.loops:
            loop.uv_select_vert_set(state)
            loop.uv_select_edge_set(state)
    if sync:
        # The UV selection above is exact; tell Blender to use it.
        bm.uv_select_sync_valid = True


# ---------------------------------------------------------------------------
# Islands
# ---------------------------------------------------------------------------

def _loop_at(face, vert):
    for loop in face.loops:
        if loop.vert is vert:
            return loop
    return None


def _uv_close(a, b):
    return (a - b).length_squared <= UV_EPS * UV_EPS


def uv_island(start_face, uv_layer, allowed):
    """Faces connected to start_face through edges whose UVs are shared (a UV island)."""
    allowed = set(allowed)
    island = {start_face}
    queue = deque([start_face])
    while queue:
        f = queue.popleft()
        for edge in f.edges:
            for g in edge.link_faces:
                if g is f or g in island or g not in allowed:
                    continue
                connected = True
                for v in edge.verts:
                    lf, lg = _loop_at(f, v), _loop_at(g, v)
                    if not _uv_close(lf[uv_layer].uv, lg[uv_layer].uv):
                        connected = False
                        break
                if connected:
                    island.add(g)
                    queue.append(g)
    return island


def uv_islands(faces, uv_layer, allowed):
    """Split `faces` into the whole UV islands (limited to `allowed`) that contain them."""
    remaining = set(faces)
    islands = []
    while remaining:
        island = uv_island(next(iter(remaining)), uv_layer, allowed)
        islands.append(island)
        remaining -= island
    return islands


def mesh_components(faces):
    """Split faces into groups connected by shared mesh edges (ignores UVs and seams)."""
    faces = set(faces)
    groups = []
    while faces:
        seed = faces.pop()
        group = {seed}
        queue = deque([seed])
        while queue:
            f = queue.popleft()
            for edge in f.edges:
                for g in edge.link_faces:
                    if g in faces:
                        faces.discard(g)
                        group.add(g)
                        queue.append(g)
        groups.append(group)
    return groups


# ---------------------------------------------------------------------------
# 2. Straighten the active quad
# ---------------------------------------------------------------------------

def straighten_quad(face, uv_layer):
    """Turn the quad's UVs into an axis-aligned rectangle around the same centre.

    Width/height are the average opposite edge lengths, the rotation snaps the
    first edge to the nearest axis, and the winding is kept.
    """
    if len(face.loops) != 4:
        raise UVToolError(f"Active face has {len(face.loops)} corners; it must be a quad")
    loops = list(face.loops)
    p = [l[uv_layer].uv.copy() for l in loops]
    w = ((p[1] - p[0]).length + (p[2] - p[3]).length) / 2
    h = ((p[3] - p[0]).length + (p[2] - p[1]).length) / 2
    area2 = sum(p[i].x * p[(i + 1) % 4].y - p[(i + 1) % 4].x * p[i].y for i in range(4))
    if w < UV_EPS or h < UV_EPS or abs(area2) < UV_EPS * UV_EPS:
        raise UVToolError("Active quad has collapsed UVs; unwrap it first (U > Unwrap)")

    e0 = p[1] - p[0]
    angle = math.atan2(e0.y, e0.x)
    snapped = round(angle / (math.pi / 2)) * (math.pi / 2)
    d = Vector((round(math.cos(snapped)), round(math.sin(snapped))))
    n = Vector((-d.y, d.x)) * (1 if area2 > 0 else -1)

    corners = [Vector((0, 0)), d * w, d * w + n * h, n * h]
    centre_old = sum(p, Vector((0, 0))) / 4
    centre_new = sum(corners, Vector((0, 0))) / 4
    offset = centre_old - centre_new
    for loop, c in zip(loops, corners):
        loop[uv_layer].uv = c + offset


# ---------------------------------------------------------------------------
# 3. Copy UVs between topologically matching face groups
# ---------------------------------------------------------------------------

def _edge_between(a, b):
    for e in a.link_edges:
        if e.other_vert(a) is b:
            return e
    return None


def _try_map(src_faces, tgt_faces, sf0, tf0, offset, reverse, place=None):
    """Grow a face/corner correspondence from (sf0 -> tf0). Returns {src_loop: tgt_loop} or None.

    place(src_face, tgt_face) -> distance; used to choose between faces on a non-manifold edge.
    """
    loop_map = {}
    vmap = {}
    used_targets = set()

    def corners(sf, tf, off, rev):
        n = len(sf.loops)
        tl = list(tf.loops)
        return [(s, tl[(off - i) % n] if rev else tl[(off + i) % n]) for i, s in enumerate(sf.loops)]

    def fits(sf, tf, off, rev):
        """True if mapping sf -> tf this way agrees with every vertex mapped so far."""
        if tf in used_targets:
            return False
        targets = set(vmap.values())
        for s, t in corners(sf, tf, off, rev):
            prev = vmap.get(s.vert)
            if prev is not None and prev is not t.vert:
                return False
            if prev is None and t.vert in targets:
                return False  # two source verts would land on one target vert
        return True

    def assign(sf, tf, off, rev):
        if not fits(sf, tf, off, rev):
            return False
        for s, t in corners(sf, tf, off, rev):
            vmap[s.vert] = t.vert
            loop_map[s] = t
        used_targets.add(tf)
        done.add(sf)
        return True

    def orient(sf2, tf2, a, b):
        """(offset, reversed) that maps sf2 onto tf2 with edge a-b on its mapped edge, or None."""
        n = len(sf2.loops)
        if len(tf2.loops) != n:
            return None
        sl, tl = list(sf2.loops), list(tf2.loops)
        j = next(i for i, l in enumerate(sl) if l.vert is a)
        k = next((i for i, l in enumerate(tl) if l.vert is vmap[a]), None)
        if k is None:
            return None
        # Which way round each face does the shared edge run (a -> b or b -> a)?
        s_dir = 1 if sl[(j + 1) % n].vert is b else -1
        tb = vmap[b]
        if tl[(k + 1) % n].vert is tb:
            t_dir = 1
        elif tl[(k - 1) % n].vert is tb:
            t_dir = -1
        else:
            return None
        rev = s_dir != t_dir
        return ((k + j) % n if rev else (k - j) % n), rev

    done = set()
    if not assign(sf0, tf0, offset, reverse):
        return None
    queue = deque([(sf0, tf0)])

    def grow():
        while queue:
            sf, tf = queue.popleft()
            for edge in sf.edges:
                s_nbrs = [g for g in edge.link_faces if g is not sf and g in src_faces]
                a, b = edge.verts
                t_edge = _edge_between(vmap[a], vmap[b])
                if t_edge is None:
                    return False
                t_nbrs = [g for g in t_edge.link_faces if g is not tf and g in tgt_faces]
                if len(s_nbrs) != len(t_nbrs):
                    return False
                if len(s_nbrs) != 1:
                    # None, or a non-manifold edge (3+ faces) where which neighbour is which is
                    # ambiguous: those faces are matched through other edges or in the second pass.
                    continue
                sf2, tf2 = s_nbrs[0], t_nbrs[0]
                if sf2 in done:
                    if loop_map[sf2.loops[0]].face is not tf2:
                        return False
                    continue
                o = orient(sf2, tf2, a, b)
                if o is None or not assign(sf2, tf2, *o):
                    return False
                queue.append((sf2, tf2))
        return True

    if not grow():
        return None
    # Second pass: faces only reachable through non-manifold edges (e.g. a fin on an edge).
    progress = True
    while progress and len(done) < len(src_faces):
        progress = False
        for sf in src_faces - done:
            for edge in sf.edges:
                a, b = edge.verts
                if a not in vmap or b not in vmap:
                    continue
                t_edge = _edge_between(vmap[a], vmap[b])
                if t_edge is None:
                    continue
                options = []
                for tf in t_edge.link_faces:
                    if tf not in tgt_faces or tf in used_targets:
                        continue
                    o = orient(sf, tf, a, b)
                    if o is not None and fits(sf, tf, *o):
                        options.append((place(sf, tf) if place else 0.0, tf, o))
                if options:
                    _, tf, o = min(options, key=lambda t: t[0])
                    assign(sf, tf, *o)
                    queue.append((sf, tf))
                    break
            if sf in done:
                progress = True
                if not grow():
                    return None
                break
    if len(done) != len(src_faces):
        return None
    return loop_map


def _centroid(verts):
    return sum((v.co for v in verts), Vector()) / max(len(verts), 1)


def match_groups(src_faces, tgt_faces, seed, mirror_x):
    """Find the corner mapping from src_faces to tgt_faces that best fits the geometry.

    Every topologically valid mapping is tried (both windings); the one whose
    vertex positions agree best (relative to each group's centre, with X
    negated when mirror_x) wins. Returns {src_loop: tgt_loop} or None.
    """
    src_faces, tgt_faces = set(src_faces), set(tgt_faces)
    if len(src_faces) != len(tgt_faces):
        return None
    if sum(len(f.loops) for f in src_faces) != sum(len(f.loops) for f in tgt_faces):
        return None
    src_verts = {v for f in src_faces for v in f.verts}
    tgt_verts = {v for f in tgt_faces for v in f.verts}
    if len(src_verts) != len(tgt_verts):
        return None
    cs, ct = _centroid(src_verts), _centroid(tgt_verts)
    # mirror_x forces a mirrored match; otherwise both are scored and the closer fit wins,
    # so left/right halves are detected without the user having to know.
    # A part that is symmetric itself fits a straight and a mirrored match equally well.
    # The first flip wins such ties: mirrored when the parts sit on opposite sides of X=0
    # (left/right halves of a character), straight otherwise (plain duplicates).
    mirror, same = Vector((-1, 1, 1)), Vector((1, 1, 1))
    if mirror_x:
        flips = [mirror]
    elif cs.x * ct.x < 0:
        flips = [mirror, same]
    else:
        flips = [same, mirror]

    best, best_score = None, math.inf
    n = len(seed.loops)
    for flip in flips:
        def place(sf, tf, flip=flip):
            return ((sf.calc_center_median() - cs) * flip - (tf.calc_center_median() - ct)).length
        for tf in tgt_faces:
            if len(tf.loops) != n:
                continue
            for reverse in (False, True):
                for offset in range(n):
                    m = _try_map(src_faces, tgt_faces, seed, tf, offset, reverse, place)
                    if m is None:
                        continue
                    score = 0.0
                    for sl, tl in m.items():
                        score += ((sl.vert.co - cs) * flip - (tl.vert.co - ct)).length_squared
                    if score < best_score - 1e-9:
                        best, best_score = m, score
    return best


def copy_uvs(loop_map, uv_layer, flip_u=False, pivot_u=0.0):
    for sl, tl in loop_map.items():
        uv = sl[uv_layer].uv.copy()
        if flip_u:
            uv.x = 2 * pivot_u - uv.x
        tl[uv_layer].uv = uv


# ---------------------------------------------------------------------------
# 4. Pack regions
# ---------------------------------------------------------------------------

PACK_REGIONS = {
    'FULL': (0.0, 0.0, 1.0, 1.0),
    'LEFT': (0.0, 0.0, 0.5, 1.0),
    'RIGHT': (0.5, 0.0, 1.0, 1.0),
    'TOP': (0.0, 0.5, 1.0, 1.0),
    'BOTTOM': (0.0, 0.0, 1.0, 0.5),
    'TOP_LEFT': (0.0, 0.5, 0.5, 1.0),
    'TOP_RIGHT': (0.5, 0.5, 1.0, 1.0),
    'BOTTOM_LEFT': (0.0, 0.0, 0.5, 0.5),
    'BOTTOM_RIGHT': (0.5, 0.0, 1.0, 0.5),
}


def uv_bounds(loops, uv_layer):
    xs = [l[uv_layer].uv.x for l in loops]
    ys = [l[uv_layer].uv.y for l in loops]
    return min(xs), min(ys), max(xs), max(ys)


def transform_uvs(loops, uv_layer, scale, offset):
    for l in loops:
        uv = l[uv_layer].uv
        l[uv_layer].uv = Vector((uv.x * scale[0] + offset[0], uv.y * scale[1] + offset[1]))


def stacked_groups(islands, uv_layer):
    """Group islands lying on top of each other (e.g. copies made by Copy to Matching).

    Two islands are stacked when they have the same number of faces and their UV
    bounding boxes overlap by at least half of the smaller box. Islands that merely
    touch are not stacked. Returns a list of lists of islands.
    """
    boxes = [uv_bounds([l for f in isl for l in f.loops], uv_layer) for isl in islands]
    parent = list(range(len(islands)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(islands)):
        for j in range(i + 1, len(islands)):
            if len(islands[i]) != len(islands[j]):
                continue
            a, b = boxes[i], boxes[j]
            ox = min(a[2], b[2]) - max(a[0], b[0])
            oy = min(a[3], b[3]) - max(a[1], b[1])
            if ox <= 0 or oy <= 0:
                continue
            smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            if smaller > 0 and ox * oy >= 0.5 * smaller:
                parent[root(j)] = root(i)
    groups = {}
    for i, isl in enumerate(islands):
        groups.setdefault(root(i), []).append(isl)
    return list(groups.values())


def reference_corners(island, uv_layer):
    """Three corners of an island with non-collinear UVs, as (face index, corner index), or None."""
    corners = [(f.index, k, l[uv_layer].uv.copy()) for f in island for k, l in enumerate(f.loops)]
    p0 = corners[0]
    p1 = max(corners, key=lambda c: (c[2] - p0[2]).length)
    d = p1[2] - p0[2]
    p2 = max(corners, key=lambda c: abs(d.cross(c[2] - p0[2])))
    if abs(d.cross(p2[2] - p0[2])) < 1e-12:
        return None
    return [(c[0], c[1]) for c in (p0, p1, p2)]


def affine_from(before, after):
    """2D affine map taking the three points `before` to `after`: returns f(Vector) -> Vector."""
    from mathutils import Matrix
    a = Matrix(((before[1].x - before[0].x, before[2].x - before[0].x),
                (before[1].y - before[0].y, before[2].y - before[0].y)))
    b = Matrix(((after[1].x - after[0].x, after[2].x - after[0].x),
                (after[1].y - after[0].y, after[2].y - after[0].y)))
    m = b @ a.inverted()
    p0, q0 = before[0].copy(), after[0].copy()
    return lambda p: q0 + m @ (p - p0)


def self_overlap(faces, uv_layer, res=128):
    """Fraction (0..1) of the faces' UV area that is covered more than once.

    Rasterises the faces' UV polygons on a res x res grid over their bounding box.
    """
    polys = [[l[uv_layer].uv.copy() for l in f.loops] for f in faces]
    if not polys:
        return 0.0
    x0, y0, x1, y1 = uv_bounds([l for f in faces for l in f.loops], uv_layer)
    sx, sy = (x1 - x0) or 1e-9, (y1 - y0) or 1e-9
    counts = {}
    for poly in polys:
        pts = [((p.x - x0) / sx * res, (p.y - y0) / sy * res) for p in poly]
        # shrink a hair towards the centre so faces that only share an edge don't count
        cx, cy = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        pts = [(cx + (px - cx) * 0.98, cy + (py - cy) * 0.98) for px, py in pts]
        i0, i1 = max(0, int(min(p[0] for p in pts))), min(res - 1, int(max(p[0] for p in pts)))
        j0, j1 = max(0, int(min(p[1] for p in pts))), min(res - 1, int(max(p[1] for p in pts)))
        n = len(pts)
        for j in range(j0, j1 + 1):
            y = j + 0.5
            for i in range(i0, i1 + 1):
                x = i + 0.5
                inside = False
                for k in range(n):
                    ax, ay = pts[k]
                    bx, by = pts[(k + 1) % n]
                    if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                        inside = not inside
                if inside:
                    counts[(i, j)] = counts.get((i, j), 0) + 1
    if not counts:
        return 0.0
    return sum(1 for c in counts.values() if c > 1) / len(counts)
