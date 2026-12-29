# SPDX-License-Identifier: GPL-3.0-or-later
"""Photo-style unwrapping and whole-character texture layout.

Works on plain Python copies of the meshes (MeshData), so it runs the same in Object and
Edit Mode, on several objects at once, and never depends on the selection or on bpy.ops.

Pipeline:  load -> project_views (optional) -> layout -> store
"""

import math
import random
import re
from collections import deque

import bmesh
import numpy as np
from mathutils import Vector

from .uv_core import UVToolError

DENSITY = "lpuv_density"  # face attribute: texture density multiplier (0 = never set = 1x)
VIEW = "lpuv_view"        # face attribute: 1 + index into VIEWS if unwrapped by Match Model, else 0
REV = "lpuv_rev"          # face attribute: number of the last texture layout (see atlas_ops undo)
SEAM_BIT = 8              # added to VIEW when the unwrap was told to cut at seams

# Outward direction, image right, image up. right x up == outward, so nothing is mirrored.
VIEWS = [
    ("Front", Vector((0, -1, 0)), Vector((1, 0, 0)), Vector((0, 0, 1))),
    ("Back", Vector((0, 1, 0)), Vector((-1, 0, 0)), Vector((0, 0, 1))),
    ("Right", Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))),
    ("Left", Vector((-1, 0, 0)), Vector((0, -1, 0)), Vector((0, 0, 1))),
    ("Top", Vector((0, 0, 1)), Vector((1, 0, 0)), Vector((0, 1, 0))),
    ("Bottom", Vector((0, 0, -1)), Vector((1, 0, 0)), Vector((0, -1, 0))),
]


class Face:
    __slots__ = ("index", "co", "normal", "area", "uv", "tris", "nbrs", "density", "view")


class MeshData:
    """One mesh in world space. `hand` is -1 when the object is mirrored (negative scale)."""
    __slots__ = ("obj", "faces", "hand")


# ---------------------------------------------------------------------------
# Load / store
# ---------------------------------------------------------------------------

def load(obj):
    me = obj.data
    editing = me.is_editmode
    if editing:
        bm = bmesh.from_edit_mesh(me)
    else:
        bm = bmesh.new()
        bm.from_mesh(me)
    try:
        uv_layer = bm.loops.layers.uv.active
        density = bm.faces.layers.float.get(DENSITY)
        view = bm.faces.layers.int.get(VIEW)
        bm.faces.ensure_lookup_table()
        bm.faces.index_update()
        mw = obj.matrix_world
        md = MeshData()
        md.obj = obj
        md.hand = -1 if mw.determinant() < 0 else 1
        md.faces = []
        corner = {}
        for f in bm.faces:
            d = Face()
            d.index = f.index
            d.co = [mw @ l.vert.co for l in f.loops]
            n = Vector()
            for i, p in enumerate(d.co):
                n += (p - d.co[0]).cross(d.co[(i + 1) % len(d.co)] - d.co[0])
            d.area = n.length / 2
            d.normal = n.normalized() * md.hand
            d.uv = [l[uv_layer].uv.copy() if uv_layer else Vector((0, 0)) for l in f.loops]
            d.tris = []
            d.density = (f[density] if density else 0.0) or 1.0
            d.view = f[view] if view else 0
            d.nbrs = []
            md.faces.append(d)
            for i, l in enumerate(f.loops):
                corner[l] = i
        for tri in bm.calc_loop_triangles():
            md.faces[tri[0].face.index].tris.append(tuple(corner[l] for l in tri))
        for e in bm.edges:
            links = list(e.link_loops)
            for la in links:
                for lb in links:
                    if la.face is lb.face:
                        continue
                    a0, a1 = corner[la], corner[la.link_loop_next]
                    b0, b1 = corner[lb], corner[lb.link_loop_next]
                    if la.vert is not lb.vert:
                        b0, b1 = b1, b0
                    # (other face, my two corners, its corners at the same two verts, seam)
                    md.faces[la.face.index].nbrs.append((lb.face.index, a0, a1, b0, b1, e.seam))
        return md
    finally:
        if not editing:
            bm.free()


def store(md, uvs=True):
    """Write UVs, density and view tags back to the mesh."""
    me = md.obj.data
    if me.is_editmode:
        bm = bmesh.from_edit_mesh(me)
        # Creating layers invalidates references, so make them all before touching faces.
        if bm.loops.layers.uv.active is None:
            bm.loops.layers.uv.new("UVMap")
        if bm.faces.layers.float.get(DENSITY) is None:
            bm.faces.layers.float.new(DENSITY)
        if bm.faces.layers.int.get(VIEW) is None:
            bm.faces.layers.int.new(VIEW)
        uv_layer = bm.loops.layers.uv.active
        density, view = bm.faces.layers.float[DENSITY], bm.faces.layers.int[VIEW]
        bm.faces.ensure_lookup_table()
        for d in md.faces:
            f = bm.faces[d.index]
            f[density], f[view] = d.density, d.view
            if uvs:
                for l, uv in zip(f.loops, d.uv):
                    l[uv_layer].uv = uv
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        return
    if not me.uv_layers:
        me.uv_layers.new(name="UVMap")
    for name, kind, values in ((DENSITY, 'FLOAT', [d.density for d in md.faces]),
                               (VIEW, 'INT', [d.view for d in md.faces])):
        attr = me.attributes.get(name) or me.attributes.new(name, kind, 'FACE')
        attr.data.foreach_set("value", values)
    if uvs:
        me.uv_layers.active.data.foreach_set("uv", [c for d in md.faces for uv in d.uv for c in uv])
    me.update()


# ---------------------------------------------------------------------------
# Overlap test
# ---------------------------------------------------------------------------

def _tri_pts(uv, tri):
    return [(uv[i][0], uv[i][1]) for i in tri]


def tris_overlap(a, b, eps):
    """True if two triangles overlap by more than `eps` (touching edges don't count)."""
    for t, o in ((a, b), (b, a)):
        for i in range(3):
            x0, y0 = t[i]
            x1, y1 = t[(i + 1) % 3]
            nx, ny = y1 - y0, x0 - x1
            length = math.hypot(nx, ny)
            if length < 1e-12:
                return False  # a collapsed triangle covers nothing
            nx, ny = nx / length, ny / length
            pt = [x * nx + y * ny for x, y in t]
            po = [x * nx + y * ny for x, y in o]
            if min(max(pt) - min(po), max(po) - min(pt)) <= eps:
                return False
    return True


class TriGrid:
    """Triangles in a hash grid, for quick 'does this overlap anything?' questions."""

    def __init__(self, cell, eps):
        self.cell, self.eps, self.cells = max(cell, 1e-9), eps, {}

    def _keys(self, t):
        c = self.cell
        xs, ys = [p[0] for p in t], [p[1] for p in t]
        for i in range(math.floor(min(xs) / c), math.floor(max(xs) / c) + 1):
            for j in range(math.floor(min(ys) / c), math.floor(max(ys) / c) + 1):
                yield i, j

    def add(self, t, tag=None):
        for k in self._keys(t):
            self.cells.setdefault(k, []).append((t, tag))

    def hits(self, t):
        seen = set()
        for k in self._keys(t):
            for other, tag in self.cells.get(k, ()):
                if id(other) not in seen:
                    seen.add(id(other))
                    if tris_overlap(t, other, self.eps):
                        yield tag


def _cell_size(polys):
    sizes = [max(max(p[0] for p in q) - min(p[0] for p in q),
                 max(p[1] for p in q) - min(p[1] for p in q)) for q in polys if q]
    return sum(sizes) / len(sizes) if sizes else 1.0


def grow_pieces(md, ids, coords, joined):
    """Split faces `ids` into connected pieces that never overlap themselves.

    coords: {face id: 2D corners}; joined(a, nbr) -> may the piece continue over this edge?
    """
    cell = _cell_size([coords[i] for i in ids])
    eps = cell * 1e-3
    todo = sorted(ids, key=lambda i: -md.faces[i].area)
    left, pieces = set(ids), []
    for seed in todo:
        if seed not in left:
            continue
        grid, piece, queue = TriGrid(cell, eps), [], deque([seed])
        tried = {seed}
        while queue:
            i = queue.popleft()
            tris = [_tri_pts(coords[i], t) for t in md.faces[i].tris]
            if any(True for t in tris for _ in grid.hits(t)):
                continue  # left for a later piece
            for t in tris:
                grid.add(t)
            piece.append(i)
            left.discard(i)
            for nb in md.faces[i].nbrs:
                if nb[0] in left and nb[0] not in tried and joined(i, nb):
                    tried.add(nb[0])
                    queue.append(nb[0])
        pieces.append(piece)
    return pieces


# ---------------------------------------------------------------------------
# Match Model: six straight-on "photos"
# ---------------------------------------------------------------------------

def project(point, view):
    _, _, right, up = VIEWS[view]
    return Vector((point.dot(right), point.dot(up)))


def best_view(normal, front_bias=0.0):
    scores = []
    for v, (_, out, _, _) in enumerate(VIEWS):
        dot = normal.dot(out)
        scores.append((dot * (1 + front_bias if v < 2 else 1) if dot > 0.3 else dot - 1, -v))
    return -max(scores)[1]


def project_views(md, ids, front_bias=0.25, use_seams=False, join_small=True):
    """Unwrap faces as seen from the front, back, sides, top and bottom (world axes, upright)."""
    ids = set(ids)
    if not ids:
        return 0
    view = {i: best_view(md.faces[i].normal, front_bias) for i in ids}

    def groups():
        coords = {i: [project(p, view[i]) for p in md.faces[i].co] for i in ids}
        return coords, grow_pieces(
            md, ids, coords, lambda a, nb: nb[0] in ids and view[nb[0]] == view[a]
            and md.faces[a].density == md.faces[nb[0]].density and not (use_seams and nb[5]))

    coords, pieces = groups()
    if join_small:
        # Slivers are no fun to paint: hand them to a neighbouring view that also sees them well.
        total = sum(md.faces[i].area for i in ids)
        for _ in range(3):
            owner = {i: k for k, p in enumerate(pieces) for i in p}
            size = [sum(md.faces[i].area for i in p) for p in pieces]
            moved = False
            for k in sorted(range(len(pieces)), key=lambda k: size[k]):
                if size[k] > 0.03 * total or len(pieces[k]) > 3:
                    continue
                votes = {}
                for i in pieces[k]:
                    for nb in md.faces[i].nbrs:
                        j = nb[0]
                        if j in ids and owner[j] != k and view[j] != view[i] and size[owner[j]] > size[k]:
                            co = md.faces[i].co
                            votes[view[j]] = votes.get(view[j], 0) + (co[nb[1]] - co[nb[2]]).length
                votes = {v: w for v, w in votes.items()
                         if all(md.faces[i].normal.dot(VIEWS[v][1]) > 0.4 for i in pieces[k])}
                if votes:
                    v = max(votes, key=votes.get)
                    for i in pieces[k]:
                        view[i] = v
                    moved = True
            if not moved:
                break
            before = (dict(view), coords, pieces)
            coords, pieces = groups()
            if len(pieces) >= len(before[2]):
                break
    # Park the pieces side by side so they are separate islands until the layout runs.
    x = 0.0
    for piece in pieces:
        pts = [p for i in piece for p in coords[i]]
        x0, y0 = min(p.x for p in pts), min(p.y for p in pts)
        x1 = max(p.x for p in pts)
        for i in piece:
            md.faces[i].uv = [Vector((p.x - x0 + x, p.y - y0)) for p in coords[i]]
            md.faces[i].view = 1 + view[i] + (SEAM_BIT if use_seams else 0)
        x += (x1 - x0) * 1.1 + 1e-3
    return len(pieces)


# ---------------------------------------------------------------------------
# Islands -> upright pieces at one common scale
# ---------------------------------------------------------------------------

def _winding(f):
    return sum(f.uv[i].x * f.uv[(i + 1) % len(f.uv)].y - f.uv[(i + 1) % len(f.uv)].x * f.uv[i].y
               for i in range(len(f.uv))) / 2


def _stretch(f):
    """UV units per world unit along the face's least foreshortened direction, per triangle."""
    for a, b, c in f.tris:
        e1, e2 = f.co[b] - f.co[a], f.co[c] - f.co[a]
        base = e1.length
        if base < 1e-12:
            continue
        x2 = e2.dot(e1) / base
        y2 = math.sqrt(max(e2.length_squared - x2 * x2, 0.0))
        if y2 < 1e-9 * base:
            continue
        u1, u2 = f.uv[b] - f.uv[a], f.uv[c] - f.uv[a]
        j00, j10 = u1.x / base, u1.y / base
        j01, j11 = (u2.x - j00 * x2) / y2, (u2.y - j10 * x2) / y2
        s = j00 ** 2 + j01 ** 2 + j10 ** 2 + j11 ** 2
        det = j00 * j11 - j01 * j10
        yield math.sqrt((s + math.sqrt(max(s * s - 4 * det * det, 0.0))) / 2), base * y2


def island_scale(md, piece):
    """A straight-on photo and an undistorted unwrap both give exactly their texture scale."""
    vals = sorted(v for i in piece for v in _stretch(md.faces[i]))
    half, run = sum(w for _, w in vals) / 2, 0.0
    for s, w in vals:
        run += w
        if run >= half and s > 1e-9:
            return s
    return 1.0


def upright_angle(md, piece, uv):
    """Rotation (radians) that makes the piece stand the way the model does."""
    dot = cross = 0.0
    views = {i: best_view(md.faces[i].normal) for i in piece}
    has_side = any(v < 4 for v in views.values())
    straight = total = 0.0
    for i in piece:
        f, v = md.faces[i], views[i]
        weight = 0.1 if has_side and v >= 4 else 1.0
        for k in range(len(f.co)):
            m = (k + 1) % len(f.co)
            p, q = project(f.co[m] - f.co[k], v), uv[i][m] - uv[i][k]
            dot += weight * q.dot(p)
            cross += weight * (q.x * p.y - q.y * p.x)
            total += q.length
            if min(abs(q.x), abs(q.y)) < 0.01 * q.length:
                straight += q.length
    if abs(dot) + abs(cross) < 1e-12:
        return 0.0
    angle = math.atan2(cross, dot)
    if total and straight / total > 0.5:
        # A straightened grid stays straight: only quarter turns.
        angle = round(angle / (math.pi / 2)) * (math.pi / 2)
    return 0.0 if abs(angle) < 1e-4 else angle


def photo_scale(md, piece):
    """Texture scale if the piece still is an exact, upright Match Model photo, else None."""
    k = None
    for i in piece:
        f = md.faces[i]
        if not f.view:
            return None
        photo = [project(p, (f.view - 1) % SEAM_BIT) for p in f.co]
        size = max((p - photo[0]).length for p in photo)
        if k is None:
            if size < 1e-9:
                return None
            k = max((uv - f.uv[0]).length for uv in f.uv) / size
            if k < 1e-9:
                return None
        if any(((p - photo[0]) * k - (uv - f.uv[0])).length > 0.01 * k * size + 1e-6
               for p, uv in zip(photo, f.uv)):
            return None
    return k


def build_pieces(md, orient=True):
    """The mesh's UV islands as [(face ids, {id: corners})], in world units x density.

    Anything overlapping is cut apart, flipped islands are un-flipped, and faces whose
    density was changed become their own island (and rejoin when it is changed back).
    """
    faces = md.faces
    span = max((max(abs(c) for c in uv) for f in faces for uv in f.uv), default=1.0) or 1.0
    near = max(1e-5, span * 1e-6)
    # Faces without usable UVs (never unwrapped) get a photo unwrap.
    dead = [f.index for f in faces if f.area > 1e-12 and abs(_winding(f)) < 1e-12]
    if dead:
        offset = max(uv.x for f in faces for uv in f.uv) + 1.0
        project_views(md, dead)
        for i in dead:
            faces[i].uv = [uv + Vector((offset, 0)) for uv in faces[i].uv]
    sign = [1 if _winding(f) >= 0 else -1 for f in faces]

    def joined(a, nb):
        b = nb[0]
        return (sign[a] == sign[b] and faces[a].density == faces[b].density
                and (faces[a].uv[nb[1]] - faces[b].uv[nb[3]]).length < near
                and (faces[a].uv[nb[2]] - faces[b].uv[nb[4]]).length < near)

    ids = [f.index for f in faces]
    raw = grow_pieces(md, ids, {i: faces[i].uv for i in ids}, joined)
    pieces = []
    for piece in raw:
        photo = photo_scale(md, piece)
        k = faces[piece[0]].density / (photo or island_scale(md, piece))
        turn = orient and not photo
        mx = md.hand * sign[piece[0]] if turn else 1
        uv = {i: [Vector((p.x * k * mx, p.y * k)) for p in faces[i].uv] for i in piece}
        if turn:
            a = upright_angle(md, piece, uv)
            if a:
                c, s = math.cos(a), math.sin(a)
                uv = {i: [Vector((c * p.x - s * p.y, s * p.x + c * p.y)) for p in pts]
                      for i, pts in uv.items()}
        pieces.append((piece, uv))
    return _rejoin(md, pieces)


def _rejoin(md, pieces):
    """Merge neighbouring pieces of the same photo (same view and density) that fit together."""
    faces = md.faces
    owner = {i: k for k, (ids, _) in enumerate(pieces) for i in ids}
    for a in range(len(pieces)):
        if pieces[a] is None:
            continue
        progress = True
        while progress:
            progress = False
            ids, uv = pieces[a]
            for i in list(ids):
                for j, a0, a1, b0, b1, seam in faces[i].nbrs:
                    b = owner[j]
                    if (b == a or not faces[i].view or faces[i].view != faces[j].view
                            or faces[i].density != faces[j].density
                            or (seam and faces[i].view > SEAM_BIT)):
                        continue
                    other, ouv = pieces[b]
                    ea, eb = uv[i][a1] - uv[i][a0], ouv[j][b1] - ouv[j][b0]
                    if (ea - eb).length > 1e-3 * max(ea.length, 1e-9):
                        continue
                    move = uv[i][a0] - ouv[j][b0]
                    placed = {k: [p + move for p in pts] for k, pts in ouv.items()}
                    cell = _cell_size(list(uv.values()))
                    grid = TriGrid(cell, cell * 1e-3)
                    for k, pts in uv.items():
                        for t in faces[k].tris:
                            grid.add(_tri_pts(pts, t))
                    if any(True for k, pts in placed.items() for t in faces[k].tris
                           for _ in grid.hits(_tri_pts(pts, t))):
                        continue
                    ids.extend(other)
                    uv.update(placed)
                    for k in other:
                        owner[k] = a
                    pieces[b] = None
                    progress = True
    return [p for p in pieces if p is not None]


# ---------------------------------------------------------------------------
# Packing: every object is a compact block, the blocks fill the texture
# ---------------------------------------------------------------------------

class Shape:
    """Outline of one piece; gives its bottom/top pixel profile at any scale."""

    def __init__(self, md, ids, uv):
        self.md, self.ids, self.uv = md, ids, uv
        pts = [p for i in ids for p in uv[i]]
        self.x0, self.y0 = min(p.x for p in pts), min(p.y for p in pts)
        self.w = max(p.x for p in pts) - self.x0
        self.h = max(p.y for p in pts) - self.y0
        edges = {}
        for i in ids:
            poly = uv[i]
            for k in range(len(poly)):
                a, b = poly[k], poly[(k + 1) % len(poly)]
                if a.x > b.x:
                    a, b = b, a
                edges[tuple(round(c, 9) for c in (a.x, a.y, b.x, b.y))] = \
                    (a.x - self.x0, a.y - self.y0, b.x - self.x0, b.y - self.y0)
        self.edges = np.array(list(edges.values()))

    def profile(self, s):
        """(bottom, top) whole-pixel heights of each pixel column the piece touches."""
        n = max(1, math.ceil(self.w * s - 1e-6))
        ax, ay, bx, by = (self.edges * s).T[:, :, None]
        left = np.arange(n)[None, :]
        lo, hi = np.maximum(ax, left), np.minimum(bx, left + 1)
        ok = lo <= hi + 1e-9
        dx = np.where(bx - ax < 1e-9, 1.0, bx - ax)
        t0, t1 = np.clip((lo - ax) / dx, 0, 1), np.clip((hi - ax) / dx, 0, 1)
        vertical = bx - ax < 1e-9
        y0 = np.where(vertical, ay, ay + (by - ay) * t0)
        y1 = np.where(vertical, by, ay + (by - ay) * t1)
        bottom = np.where(ok, np.minimum(y0, y1), np.inf).min(axis=0)
        top = np.where(ok, np.maximum(y0, y1), -np.inf).max(axis=0)
        bottom = np.floor(bottom + 1e-6).astype(int)
        return bottom, np.maximum(np.ceil(top - 1e-6).astype(int), bottom + 1)


def _drop(profiles, width, gap):
    """Drop pieces like Tetris blocks into a strip. Returns (positions, used width, height)."""
    sky = np.full(width + 2 * gap, -gap)
    out, used, height = [], 0, 0
    for bottom, top, grown in profiles:
        n, m = len(bottom), len(grown)
        if n > width:
            return None
        windows = np.lib.stride_tricks.sliding_window_view(sky, m)
        y = (windows - grown).max(axis=1) + gap
        x = int(np.lexsort((np.arange(len(y)), y))[0])
        y = int(y[x])
        out.append((x, y))
        span = slice(x + gap, x + gap + n)
        sky[span] = np.maximum(sky[span], y + top)
        used, height = max(used, x + n), max(height, y + int(top.max()))
    return out, used, height


def _blocks(shapes, s, gap, limit, thorough):
    """Alternative arrangements of one object's pieces: [(w, h, positions)]."""
    prof = []
    for sh in shapes:
        bottom, top = sh.profile(s)
        padded = np.pad(bottom, 2 * gap, constant_values=1 << 30)
        grown = np.lib.stride_tricks.sliding_window_view(padded, 2 * gap + 1).min(axis=1)
        prof.append((bottom, top, grown))
    high, wide = [int(p[1].max()) for p in prof], [len(p[0]) for p in prof]
    orders = [sorted(range(len(prof)), key=key) for key in (
        lambda i: (-high[i] * 4 - wide[i], i), lambda i: (-high[i] * wide[i], i), lambda i: (-wide[i], i))]
    aspects = [0.14 * 1.2 ** k for k in range(21)]  # width to height, 0.14 to 5.4
    if not thorough:
        orders, aspects = orders[:1], aspects[1::3]
    area = sum(int((p[1] - p[0] + gap).sum()) for p in prof)
    widest = max(len(p[0]) for p in prof)
    found = {}
    for aspect in aspects:
        w = min(limit, max(widest, round(math.sqrt(area * 1.2 * aspect))))
        if w in found or w < widest:
            continue
        for order in orders:
            r = _drop([prof[i] for i in order], w, gap)
            if r and r[2] <= limit and (w not in found or r[2] < found[w][1]):
                pos = [None] * len(prof)
                for i, p in zip(order, r[0]):
                    pos[i] = p
                found[w] = (r[1], r[2], pos)
    return _pareto(found.values())  # drop arrangements that another one beats on both sides


def _fit_rects(options, order, size, rule):
    """MaxRects: place one option per object into a size x size square, or None."""
    free, out = [(0, 0, size, size)], {}
    for k in order:
        best = None
        for o, (w, h, _) in enumerate(options[k]):
            for fx, fy, fw, fh in free:
                if w <= fw and h <= fh:
                    rest = (min(fw - w, fh - h), max(fw - w, fh - h))
                    score = (rest if rule == 0 else (fy + h, fx) if rule == 1 else
                             (fx + w, fy) if rule == 2 else (fw * fh - w * h, rest[0]))
                    if best is None or score < best[0]:
                        best = (score, o, fx, fy, w, h)
        if best is None:
            return None
        _, o, x, y, w, h = best
        out[k] = (o, x, y)
        cut = []
        for fx, fy, fw, fh in free:
            if x >= fx + fw or x + w <= fx or y >= fy + fh or y + h <= fy:
                cut.append((fx, fy, fw, fh))
                continue
            if x > fx:
                cut.append((fx, fy, x - fx, fh))
            if x + w < fx + fw:
                cut.append((x + w, fy, fx + fw - x - w, fh))
            if y > fy:
                cut.append((fx, fy, fw, y - fy))
            if y + h < fy + fh:
                cut.append((fx, y + h, fw, fy + fh - y - h))
        cut = list(set(cut))
        free = [r for r in cut if not any(
            q is not r and q[0] <= r[0] and q[1] <= r[1]
            and q[0] + q[2] >= r[0] + r[2] and q[1] + q[3] >= r[1] + r[3] for q in cut)]
    return out


# "Body" arrangement: which part of the character goes where, from the objects' names.
# The first match wins, so "forearm" is an arm and "hand_armor" a hand.
BODY_PARTS = (
    ("head", r"head|face|fece|hair|skull"),
    ("hands", r"hand|glove|finger|fist"),
    ("feet", r"feet|foot|shoe|boot|toe"),
    ("hips", r"thigh|hip|pelvis|skirt|shorts|pants|waist"),
    ("legs", r"leg|shin|calf|knee"),
    ("arms", r"arm|sleeve|elbow"),
    ("neck", r"neck|collar|scarf"),
    ("chest", r"chest|torso|body|breast|spine|shirt|jacket"),
)
# "|" = side by side, "-" = on top of each other (first one at the top).
BODY_TREE = ("|", "head", ("-",
             ("|", "feet", ("-", ("|", "legs", "hands"), "hips", "chest", "other")),
             ("|", "arms", "neck")))


def body_part(name):
    return next((part for part, words in BODY_PARTS if re.search(words, name, re.IGNORECASE)), "other")


def body_arrangement(names):
    """BODY_TREE filled in with object numbers, or None if the names don't describe a body."""
    parts = {}
    for k, name in enumerate(names):
        parts.setdefault(body_part(name), []).append(k)
    if "head" not in parts or len(parts) < 3 or any(len(v) > 3 for v in parts.values()):
        return None

    def fill(node):
        if isinstance(node, str):
            found = parts.get(node, [])
            # several objects for one part: try them both side by side and stacked
            return None if not found else found[0] if len(found) == 1 else ("?", *found)
        kids = [c for c in map(fill, node[1:]) if c is not None]
        return None if not kids else kids[0] if len(kids) == 1 else (node[0], *kids)
    return fill(BODY_TREE)


def _pareto(shapes):
    best = []
    for b in sorted(shapes, key=lambda b: (b[0], b[1])):
        if not best or b[1] < best[-1][1]:
            best.append(b)
    return best


def _tree_shapes(node, options, room):
    """All useful (width, height, how) of an arrangement."""
    if isinstance(node, int):
        return _pareto((w, h, o) for o, (w, h, _) in enumerate(options[node]))
    kinds = "|-" if node[0] == "?" else node[0]
    out = []
    for kind in kinds:
        acc = [(0, 0, ())]
        for child in node[1:]:
            shapes = _tree_shapes(child, options, room)
            acc = _pareto((w, h, how + (c,)) for aw, ah, how in acc for c in shapes
                          for w, h in [(aw + c[0], max(ah, c[1])) if kind == "|"
                                       else (max(aw, c[0]), ah + c[1])] if w <= room and h <= room)
        out += [(w, h, (kind, how)) for w, h, how in acc]
    return _pareto(out)


def _tree_place(node, shape, x, y, w, h, bottom, out):
    """Put a shape into the box x, y, w, h. Spare room is spread evenly between the parts."""
    if isinstance(node, int):
        out[node] = (shape[2], x, y if bottom else y + h - shape[1])
        return
    kind, shapes = shape[2]
    spare = (w - shape[0]) if kind == "|" else (h - shape[1])
    steps = len(shapes) - 1
    top = y + h
    for k, (child, c) in enumerate(zip(node[1:], shapes)):
        extra = spare * (k + 1) // steps - spare * k // steps if k < steps else 0
        if kind == "|":
            _tree_place(child, c, x, y, c[0], h, bottom, out)
            x += c[0] + extra
        else:
            _tree_place(child, c, x, top - c[1], w, c[1], bottom or k == steps, out)
            top -= c[1] + extra


def _fit_tree(tree, options, room):
    shapes = [c for c in _tree_shapes(tree, options, room) if c[0] <= room and c[1] <= room]
    if not shapes:
        return None
    out = {}
    _tree_place(tree, min(shapes, key=lambda c: c[0]), 0, 0, room, room, False, out)
    return out


def _try_layout(objects, s, size, gap, object_gap, thorough, tree=None):
    inner = size - 2 * gap
    options = []
    for shapes in objects:
        blocks = _blocks(shapes, s, gap, inner, thorough)
        if not blocks:
            return None
        options.append([(w + object_gap, h + object_gap, pos) for w, h, pos in blocks])
    room = inner + object_gap
    if sum(min(w * h for w, h, _ in o) for o in options) > room * room:
        return None
    if tree is not None:
        fit = _fit_tree(tree, options, room)
        return fit and [(x + gap, y + gap, options[k][o][2]) for k, (o, x, y) in sorted(fit.items())]
    n = range(len(options))
    keys = [lambda k: -min(w * h for w, h, _ in options[k]),
            lambda k: -min(max(w, h) for w, h, _ in options[k]),
            lambda k: -max(h for _, h, _ in options[k]),
            lambda k: -max(w for w, _, _ in options[k])]
    tries = [sorted(n, key=key) for key in keys]
    rng = random.Random(1)  # fixed seed: the same input always gives the same layout
    for _ in range(40 if thorough and len(options) > 2 else 0):
        # shuffled, but still roughly big objects first
        noise = {k: keys[0](k) * rng.uniform(0.4, 1.6) for k in n}
        tries.append(sorted(n, key=noise.get))
    for order in tries:
        for rule in range(4):
            fit = _fit_rects(options, order, room, rule)
            if fit:
                return [(x + gap, y + gap, options[k][o][2])
                        for k, (o, x, y) in sorted(fit.items())]
    return None


def layout(meshes, size=512, gap=4, object_gap=8, orient=True, thorough=True, arrange='TIGHT'):
    """Lay out all islands of all meshes in the 0-1 square, at one common scale, upright.

    Every object's islands stay together in a block. `gap` pixels separate islands (and the
    texture border), `object_gap` pixels separate objects. thorough=False is ~4x faster
    and slightly looser (for the live slider). arrange='BODY' puts the
    head left and the body parts in fixed places, if the object names allow it. Returns a dict of statistics.
    """
    object_gap = max(gap, object_gap)
    if 2 * gap >= size:
        raise UVToolError("Margin is too large for this texture size")
    meshes = [md for md in meshes if md.faces]
    objects = [[Shape(md, ids, uv) for ids, uv in build_pieces(md, orient)] for md in meshes]
    if not objects:
        raise UVToolError("The selected objects have no faces")
    area = sum(sum(abs(_poly_area(sh.uv[i])) for i in sh.ids) for shapes in objects for sh in shapes)
    if area < 1e-12:
        raise UVToolError("The selected faces have no area to unwrap")
    tree = body_arrangement([md.obj.name for md in meshes]) if arrange == 'BODY' else None
    # Search for the largest scale (pixels per world unit) that fits.
    high = size / math.sqrt(area)
    low, best, probe = 0.0, None, high * 0.6
    for _ in range(24):
        fit = _try_layout(objects, probe, size, gap, object_gap, thorough, tree)
        if fit:
            low, best = probe, (probe, fit)
        else:
            high = probe
        if best and high - low < 0.01 * high:
            break
        probe = (low + high) / 2 if best else probe * 0.6
    if best is None:
        raise UVToolError("The islands don't fit: lower the margins or use a larger texture")
    s, fit = best
    for shapes, (bx, by, pos) in zip(objects, fit):
        for sh, (px, py) in zip(shapes, pos):
            for i in sh.ids:
                sh.md.faces[i].uv = [Vector((((p.x - sh.x0) * s + bx + px) / size,
                                             ((p.y - sh.y0) * s + by + py) / size)) for p in sh.uv[i]]
    return {"islands": sum(len(o) for o in objects), "objects": len(objects),
            "pixels_per_unit": s, "body": tree is not None, "used": area * s * s / (size * size)}


def _poly_area(p):
    return sum(p[i].x * p[(i + 1) % len(p)].y - p[(i + 1) % len(p)].x * p[i].y for i in range(len(p))) / 2


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------

def uv_islands(md):
    """Lists of face ids that hang together in the UV map."""
    faces = md.faces
    span = max((max(abs(c) for c in uv) for f in faces for uv in f.uv), default=1.0) or 1.0
    near = max(1e-5, span * 1e-6)
    left, out = set(range(len(faces))), []
    while left:
        island = [left.pop()]
        for a in island:  # grows while we walk it
            for b, a0, a1, b0, b1, _ in faces[a].nbrs:
                if (b in left and (faces[a].uv[a0] - faces[b].uv[b0]).length < near
                        and (faces[a].uv[a1] - faces[b].uv[b1]).length < near):
                    left.discard(b)
                    island.append(b)
        out.append(island)
    return out


def equalize(meshes, picked):
    """Give all islands with a picked face the same texture area per area on the model.

    picked: {mesh number: face ids}. Every island is resized around its own middle; together they
    keep the area they had. The sizes are also kept as density, so a later layout() repeats them.
    Returns (resized islands as [(mesh number, face ids)], islands skipped for having no UV area).
    """
    chosen, skipped, units = [], 0, []
    for m, md in enumerate(meshes):
        want = set(picked.get(m, ()))
        for ids in uv_islands(md):
            world = sum(md.faces[i].area for i in ids)
            flat = sum(abs(_poly_area(md.faces[i].uv)) for i in ids)
            if world < 1e-12 or flat < 1e-12:
                skipped += not want.isdisjoint(ids)
                continue
            scale = photo_scale(md, ids) or island_scale(md, ids)  # what layout() goes by
            units.append((scale / md.faces[ids[0]].density, world))
            if not want.isdisjoint(ids):
                chosen.append((m, ids, scale, world, flat))
    if len(chosen) < 2:
        return [], skipped
    # Texture scale that stands for density 1 (the middle one, so odd islands don't matter)
    units.sort()
    half, unit = sum(w for _, w in units) / 2, units[-1][0]
    for value, w in units:
        half -= w
        if half <= 0:
            unit = value
            break
    target = sum(c[4] for c in chosen) / sum(c[3] for c in chosen)
    for m, ids, scale, world, flat in chosen:
        faces = meshes[m].faces
        k = math.sqrt(target * world / flat)
        xs, ys = [uv.x for i in ids for uv in faces[i].uv], [uv.y for i in ids for uv in faces[i].uv]
        mid = Vector(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
        density = min(max(round(scale * k / unit, 4), 0.1), 8.0)
        for i in ids:
            faces[i].uv = [mid + (uv - mid) * k for uv in faces[i].uv]
            faces[i].density = density
    return [(m, ids) for m, ids, *_ in chosen], skipped


def find_problems(meshes, size=512):
    """{problem: set of (mesh number, face id)} for overlapping, flipped, collapsed, outside."""
    bad = {"overlapping": set(), "flipped": set(), "collapsed": set(), "outside": set()}
    cell = _cell_size([f.uv for md in meshes for f in md.faces])
    grid = TriGrid(max(cell, 1e-3), 0.05 / size)
    for m, md in enumerate(meshes):
        for f in md.faces:
            key = (m, f.index)
            w = _winding(f)
            if any(min(uv) < -1e-5 or max(uv) > 1 + 1e-5 for uv in f.uv):
                bad["outside"].add(key)
            if abs(w) < 1e-12:
                if f.area > 1e-12:
                    bad["collapsed"].add(key)
                continue
            if w * md.hand < 0:
                bad["flipped"].add(key)
            tris = [_tri_pts(f.uv, t) for t in f.tris]
            for t in tris:
                for other in grid.hits(t):
                    bad["overlapping"].update((key, other))
            for t in tris:
                grid.add(t, key)
    return bad
