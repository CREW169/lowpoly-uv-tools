# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure bmesh helpers: no operators, no UI. Raise UVToolError for user-facing failures."""

import math
from collections import deque

from mathutils import Vector

UV_EPS = 1e-5


class UVToolError(Exception):
    """An error whose message is shown to the user as-is."""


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


def _try_map(src_faces, tgt_faces, sf0, tf0, offset, reverse):
    """Grow a face/corner correspondence from (sf0 -> tf0). Returns {src_loop: tgt_loop} or None."""
    n0 = len(sf0.loops)
    loop_map = {}
    vmap = {}
    used_targets = set()

    def assign(sf, tf, off, rev):
        n = len(sf.loops)
        sl, tl = list(sf.loops), list(tf.loops)
        for i in range(n):
            t = tl[(off - i) % n] if rev else tl[(off + i) % n]
            s = sl[i]
            prev = vmap.get(s.vert)
            if prev is not None and prev is not t.vert:
                return False
            vmap[s.vert] = t.vert
            loop_map[s] = t
        used_targets.add(tf)
        return True

    if not assign(sf0, tf0, offset, reverse):
        return None
    done = {sf0}
    queue = deque([(sf0, tf0)])
    while queue:
        sf, tf = queue.popleft()
        for edge in sf.edges:
            s_nbrs = [g for g in edge.link_faces if g is not sf and g in src_faces]
            a, b = edge.verts
            t_edge = _edge_between(vmap[a], vmap[b])
            if t_edge is None:
                return None
            t_nbrs = [g for g in t_edge.link_faces if g is not tf and g in tgt_faces]
            if len(s_nbrs) != len(t_nbrs):
                return None
            if not s_nbrs:
                continue
            if len(s_nbrs) > 1:
                return None  # non-manifold inside the group: too ambiguous to match
            sf2, tf2 = s_nbrs[0], t_nbrs[0]
            if sf2 in done:
                if loop_map[sf2.loops[0]].face is not tf2:
                    return None
                continue
            if tf2 in used_targets or len(sf2.loops) != len(tf2.loops):
                return None
            # Orient sf2 -> tf2 from the shared edge's mapped vertices.
            n = len(sf2.loops)
            sl, tl = list(sf2.loops), list(tf2.loops)
            j = next(i for i, l in enumerate(sl) if l.vert is a)
            k = next((i for i, l in enumerate(tl) if l.vert is vmap[a]), None)
            if k is None:
                return None
            # Which way round the face does the shared edge run (a -> b or b -> a)?
            s_dir = 1 if sl[(j + 1) % n].vert is b else -1
            tb = vmap[b]
            if tl[(k + 1) % n].vert is tb:
                t_dir = 1
            elif tl[(k - 1) % n].vert is tb:
                t_dir = -1
            else:
                return None
            rev = s_dir != t_dir
            off = (k + j) % n if rev else (k - j) % n
            if not assign(sf2, tf2, off, rev):
                return None
            done.add(sf2)
            queue.append((sf2, tf2))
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
    flip = Vector((-1, 1, 1)) if mirror_x else Vector((1, 1, 1))

    best, best_score = None, math.inf
    n = len(seed.loops)
    for tf in tgt_faces:
        if len(tf.loops) != n:
            continue
        for reverse in (mirror_x, not mirror_x):
            for offset in range(n):
                m = _try_map(src_faces, tgt_faces, seed, tf, offset, reverse)
                if m is None:
                    continue
                score = 0.0
                for sl, tl in m.items():
                    score += ((sl.vert.co - cs) * flip - (tl.vert.co - ct)).length_squared
                if score < best_score:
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
