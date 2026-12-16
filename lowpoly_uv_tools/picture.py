# SPDX-License-Identifier: GPL-3.0-or-later
"""Draws the layout as a picture (no GPU needed): the texture colored by object and by view,
and the model from the front and back. Sizes and colors are shared with the live overlay."""

import math

import numpy as np

from . import atlas

# One color per object, in scene order.
OBJECT_COLORS = [(31, 119, 180), (255, 127, 14), (44, 160, 44), (214, 39, 40), (148, 103, 189),
                 (140, 86, 75), (227, 119, 194), (127, 127, 127), (188, 189, 34), (23, 190, 207)]
# One color per view: front, back, right, left, top, bottom; last one: not from Match Model.
VIEW_COLORS = [(238, 102, 102), (102, 102, 238), (102, 204, 102), (204, 204, 85), (85, 204, 204),
               (204, 102, 204), (170, 170, 170)]
OBJECT_ALPHA = 0.7


def object_color(k):
    return tuple(c / 255 for c in OBJECT_COLORS[k % len(OBJECT_COLORS)])


def view_color(face):
    return tuple(c / 255 for c in VIEW_COLORS[(face.view - 1) % atlas.SEAM_BIT if face.view else 6])


def label_point(md):
    """Where an object's name goes: the middle of its faces."""
    mids = [(sum(p.x for p in f.uv) / len(f.uv), sum(p.y for p in f.uv) / len(f.uv)) for f in md.faces]
    return sum(m[0] for m in mids) / len(mids), sum(m[1] for m in mids) / len(mids)


class Canvas:
    """RGB image with the origin at the bottom left, like UVs."""

    def __init__(self, w, h):
        self.px = np.ones((h, w, 3), dtype=np.float32)

    def _blend(self, x0, y0, cover, color):
        h, w = cover.shape
        part = self.px[y0:y0 + h, x0:x0 + w]
        part += (np.array(color, dtype=np.float32) - part) * cover[:, :, None]

    def _box(self, xs, ys, pad):
        h, w = self.px.shape[:2]
        x0, x1 = max(0, math.floor(min(xs) - pad)), min(w, math.ceil(max(xs) + pad))
        y0, y1 = max(0, math.floor(min(ys) - pad)), min(h, math.ceil(max(ys) + pad))
        return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None

    def polygon(self, pts, color, alpha=1.0, smooth=4):
        box = self._box([p[0] for p in pts], [p[1] for p in pts], 0)
        if not box:
            return
        x0, y0, x1, y1 = box
        n = smooth
        x = x0 + (np.arange((x1 - x0) * n) + 0.5)[None, :] / n
        y = y0 + (np.arange((y1 - y0) * n) + 0.5)[:, None] / n
        inside = np.zeros((y.shape[0], x.shape[1]), dtype=bool)
        for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
            if ay != by:
                inside ^= ((ay > y) != (by > y)) & (x < ax + (y - ay) * (bx - ax) / (by - ay))
        cover = inside.reshape(y1 - y0, n, x1 - x0, n).mean(axis=(1, 3), dtype=np.float32)
        self._blend(x0, y0, cover * alpha, color)

    def line(self, a, b, width=1.0, color=(0, 0, 0), alpha=1.0):
        box = self._box((a[0], b[0]), (a[1], b[1]), width + 1)
        if not box:
            return
        x0, y0, x1, y1 = box
        x, y = np.arange(x0, x1)[None, :] + 0.5, np.arange(y0, y1)[:, None] + 0.5
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = np.clip(((x - a[0]) * dx + (y - a[1]) * dy) / max(dx * dx + dy * dy, 1e-12), 0, 1)
        dist = np.hypot(x - a[0] - t * dx, y - a[1] - t * dy)
        cover = np.clip(width / 2 + 0.5 - dist, 0, 1) * min(1.0, width)
        self._blend(x0, y0, (cover * alpha).astype(np.float32), color)

    def text(self, x, y, string, size, align="center", bold=False, color=(0, 0, 0)):
        """align: center / right / top (= centered below y). y is the baseline or the middle."""
        mask = _text_mask(string, size)
        if mask is None:
            return
        if bold:
            for _ in range(max(1, round(size / 14))):
                mask = np.maximum(mask, np.pad(mask, ((0, 0), (1, 0)))[:, :-1])
        h, w = mask.shape
        left = x - w if align == "right" else x - w / 2
        low = y if align == "center" else y - h / 2 if align == "right" else y - h
        left, low = round(left), round(low)
        H, W = self.px.shape[:2]
        cx0, cy0 = max(0, -left), max(0, -low)
        cx1, cy1 = min(w, W - left), min(h, H - low)
        if cx1 > cx0 and cy1 > cy0:
            self._blend(left + cx0, low + cy0, mask[cy0:cy1, cx0:cx1], color)


def _text_mask(string, size):
    """The text's coverage, cropped to the ink, or None if this Blender can't draw into images."""
    import blf
    import imbuf
    if not hasattr(blf, "bind_imbuf") or not hasattr(imbuf.types.ImBuf, "with_buffer"):
        return None
    blf.size(0, size)
    w, h = (math.ceil(v) for v in blf.dimensions(0, string + "Ag"))
    buf = imbuf.new((w + 8, h * 2 + 8))
    blf.color(0, 1, 1, 1, 1)
    with blf.bind_imbuf(0, buf):
        blf.position(0, 4, h // 2 + 4, 0)
        blf.draw_buffer(0, string)
    with buf.with_buffer() as view:
        a = np.array(view)
    a = a[:, :, 3].astype(np.float32) / (255 if a.dtype == np.uint8 else 1)
    rows, cols = np.flatnonzero(a.max(axis=1) > 0.02), np.flatnonzero(a.max(axis=0) > 0.02)
    if not len(rows):
        return None
    return np.pad(a[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1], ((0, 0), (0, 1)))


# ---------------------------------------------------------------------------
# The panels
# ---------------------------------------------------------------------------

def _draw_texture(canvas, meshes, x, y, size, by_view, unit, names):
    for k, md in enumerate(meshes):
        for f in md.faces:
            pts = [(x + p.x * size, y + p.y * size) for p in f.uv]
            if by_view:
                canvas.polygon(pts, view_color(f))
            else:
                canvas.polygon(pts, object_color(k), OBJECT_ALPHA)
        drawn = set()
        for f in md.faces:
            for a, b in zip(f.uv, f.uv[1:] + f.uv[:1]):
                key = frozenset((tuple(round(c, 6) for c in a), tuple(round(c, 6) for c in b)))
                if key not in drawn:
                    drawn.add(key)
                    canvas.line((x + a.x * size, y + a.y * size), (x + b.x * size, y + b.y * size), 0.55 * unit)
    if names:
        for md in meshes:
            lx, ly = label_point(md)
            canvas.text(x + lx * size, y + ly * size, md.obj.name, 11 * unit, bold=True)


def texture_map(meshes, size):
    """The left square alone, exactly as large as the texture."""
    canvas = Canvas(size, size)
    _draw_texture(canvas, meshes, 0, 0, size, False, max(1.0, size / 700), names=False)
    return canvas.px


def _ticks(lo, hi, count=9):
    raw = (hi - lo) / count
    base = 10 ** math.floor(math.log10(raw))
    step = next(m * base for m in (1, 2, 2.5, 5, 10) if m * base >= raw * 0.999)
    digits = max(1, -math.floor(math.log10(step) + 1e-9) + (1 if abs(step / base - 2.5) < 1e-6 else 0))
    first = math.ceil(lo / step - 1e-6)
    out = []
    while first * step <= hi + 1e-6 * step:
        out.append((first * step, f"{first * step + 0.0:.{digits}f}".replace("-", "\u2212")))
        first += 1
    return out


def _frame(canvas, x, y, w, h, xticks, yticks, unit):
    """Axis box; ticks are (pixel offset, label)."""
    for a, b in (((x, y), (x + w, y)), ((x, y + h), (x + w, y + h)), ((x, y), (x, y + h)),
                 ((x + w, y), (x + w, y + h))):
        canvas.line(a, b, 0.8 * unit)
    for d, label in xticks:
        canvas.line((x + d, y), (x + d, y - 3.5 * unit), 0.8 * unit)
        canvas.text(x + d, y - 6.5 * unit, label, 8.5 * unit, "top")
    for d, label in yticks:
        canvas.line((x, y + d), (x - 3.5 * unit, y + d), 0.8 * unit)
        canvas.text(x - 6.5 * unit, y + d, label, 8.5 * unit, "right")


def _draw_model(canvas, meshes, view, mid, unit):
    """The model seen straight from a view, nearest faces last."""
    _, out, right, _ = atlas.VIEWS[view]
    items = [(f, [tuple(atlas.project(p, view)) for p in f.co]) for md in meshes for f in md.faces
             if f.normal.dot(out) > 0]
    items.sort(key=lambda it: sum(p.dot(out) for p in it[0].co) / len(it[0].co))
    every = [tuple(atlas.project(p, view)) for md in meshes for f in md.faces for p in f.co]
    x0, x1 = min(p[0] for p in every), max(p[0] for p in every)
    y0, y1 = min(p[1] for p in every), max(p[1] for p in every)
    pad_x, pad_y = max(x1 - x0, 1e-6) * 0.05, max(y1 - y0, 1e-6) * 0.05
    x0, x1, y0, y1 = x0 - pad_x, x1 + pad_x, y0 - pad_y, y1 + pad_y
    k = min(410 * unit / (y1 - y0), 352 * unit / (x1 - x0))
    w, h = (x1 - x0) * k, (y1 - y0) * k
    x, y = mid - w / 2, 22 * unit + (410 * unit - h) / 2
    for f, pts in items:
        pts = [(x + (p[0] - x0) * k, y + (p[1] - y0) * k) for p in pts]
        canvas.polygon(pts, view_color(f))
        for a, b in zip(pts, pts[1:] + pts[:1]):
            canvas.line(a, b, 0.45 * unit)
    # Both figures are labelled with the model's own X, as seen from the front.
    _frame(canvas, x, y, w, h, [((v - x0) * k, s) for v, s in _ticks(x0, x1, 9)],
           [((v - y0) * k, s) for v, s in _ticks(y0, y1, 9)], unit)


def overview(meshes, size):
    """The whole picture. The two squares are as large as the texture (at least 512 px)."""
    side = size * math.ceil(512 / size)
    unit = side / 352
    canvas = Canvas(round(1540 * unit), round(440 * unit))
    ticks = [(v * side, f"{v:.1f}") for v in (0, 0.2, 0.4, 0.6, 0.8, 1)]
    y = round(50 * unit)
    for x, by_view in ((round(26 * unit), False), (round(411 * unit), True)):
        _draw_texture(canvas, meshes, x, y, side, by_view, unit, names=not by_view)
        _frame(canvas, x, y, side, side, ticks, ticks, unit)
    _draw_model(canvas, meshes, 0, 971 * unit, unit)
    _draw_model(canvas, meshes, 1, 1356 * unit, unit)
    return canvas.px
