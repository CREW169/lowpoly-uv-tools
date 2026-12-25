# SPDX-License-Identifier: GPL-3.0-or-later
"""Live grouping in the UV Editor: every object of the texture gets a color, a frame and its name."""

import bpy
from bpy.app.handlers import persistent

from . import atlas, atlas_ops, picture, uv_core

_handle = None
_cache = {}  # {_key(): groups}; what draw() shows
_stale = True  # the scene changed since the cache was built
WAIT = 0.05  # seconds between looks at whether the running tool has finished


def texture_group(context):
    """Objects of the active object's texture (or of the only texture there is), in scene order."""
    meshes = [o for o in context.scene.objects if o.type == 'MESH' and o.get(atlas_ops.GROUP)]
    active = context.view_layer.objects.active
    group = active.get(atlas_ops.GROUP) if active is not None else None
    if group is None and len({o[atlas_ops.GROUP] for o in meshes}) == 1:
        group = meshes[0][atlas_ops.GROUP]
    out, seen = [], set()
    for o in meshes:
        if o[atlas_ops.GROUP] == group and o.data not in seen:
            seen.add(o.data)
            out.append(o)
    return out


def build(context, by_view):
    """What to draw, in UV coordinates: [{name, color, at, box, tris: {color: [points]}, lines}]"""
    out = []
    for k, obj in enumerate(texture_group(context)):
        md = atlas.load(obj)
        if not md.faces:
            continue
        tris, lines = {}, []
        for f in md.faces:
            color = picture.view_color(f) if by_view else picture.object_color(k)
            tris.setdefault(color, []).extend(tuple(f.uv[i]) for t in f.tris for i in t)
            for a, b in zip(f.uv, f.uv[1:] + f.uv[:1]):
                lines += [tuple(a), tuple(b)]
        xs, ys = [p[0] for p in lines], [p[1] for p in lines]
        out.append({"name": obj.name, "color": picture.object_color(k), "at": picture.label_point(md),
                    "box": (min(xs), min(ys), max(xs), max(ys)), "tris": tris, "lines": lines})
    return out


def _key(context, by_view):
    return (context.scene.name, by_view, getattr(context.view_layer.objects.active, "name", None))


def groups(context, by_view):
    """Up-to-date groups. Reads the meshes: never call this from draw() (see uv_core.tool_running)."""
    global _stale
    key = _key(context, by_view)
    if _stale:
        _cache.clear()
        _stale = False
    if key not in _cache:
        _cache[key] = build(context, by_view)
    return _cache[key]


def _tag_redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                area.tag_redraw()


def _refresh():
    """Timer: rebuild the groups, but only once no tool is holding on to the meshes."""
    if uv_core.tool_running():
        return WAIT
    for window in bpy.context.window_manager.windows:
        settings = getattr(window.scene, "lowpoly_uv", None)
        if settings is None or not settings.show_groups:
            continue
        if any(area.type == 'IMAGE_EDITOR' for area in window.screen.areas):
            with bpy.context.temp_override(window=window):
                groups(bpy.context, settings.color_by == 'VIEW')
    _tag_redraw()
    return None


def _request():
    if not bpy.app.background and not bpy.app.timers.is_registered(_refresh):
        bpy.app.timers.register(_refresh, first_interval=0.0, persistent=True)


def draw():
    context = bpy.context
    settings = getattr(context.scene, "lowpoly_uv", None)
    space = context.space_data
    if settings is None or not settings.show_groups or not getattr(space, "show_gizmo", True):
        return
    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader
    by_view = settings.color_by == 'VIEW'
    moving = uv_core.tool_running()
    key = _key(context, by_view)
    if _stale or key not in _cache:
        _request()  # drawing must not read the meshes itself
    found = _cache.get(key)
    if not found:
        return
    v2d = context.region.view2d
    ox, oy = v2d.view_to_region(0, 0, clip=False)
    big = 1000  # view_to_region rounds to whole pixels: measure over a long distance
    sx = (v2d.view_to_region(big, 0, clip=False)[0] - ox) / big
    sy = (v2d.view_to_region(0, big, clip=False)[1] - oy) / big

    def to_px(points):
        return [(ox + x * sx, oy + y * sy) for x, y in points]

    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    gpu.state.blend_set('ALPHA')
    # only frames and names: don't cover what is being painted or moved
    painting = space.mode == 'PAINT' or (moving and _stale)
    try:
        if not painting:  # fade the texture to white so the colors look like in the picture
            shader.uniform_float("color", (1, 1, 1, settings.group_opacity))
            batch_for_shader(shader, 'TRIS', {"pos": to_px(
                [(0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1)])}).draw(shader)
        for g in found:
            if not painting:
                for color, points in g["tris"].items():
                    if not by_view:  # mixed with white beforehand, exactly like the picture
                        color = tuple(1 + (c - 1) * picture.OBJECT_ALPHA for c in color)
                    shader.uniform_float("color", (*color, settings.group_opacity))
                    batch_for_shader(shader, 'TRIS', {"pos": to_px(points)}).draw(shader)
                shader.uniform_float("color", (0, 0, 0, 0.8))
                batch_for_shader(shader, 'LINES', {"pos": to_px(g["lines"])}).draw(shader)
            x0, y0, x1, y1 = g["box"]
            (x0, y0), (x1, y1) = to_px([(x0, y0), (x1, y1)])
            x0, y0, x1, y1 = x0 - 2, y0 - 2, x1 + 2, y1 + 2
            shader.uniform_float("color", (*g["color"], 1))
            batch_for_shader(shader, 'LINES', {"pos": [(x0, y0), (x1, y0), (x1, y0), (x1, y1), (x1, y1),
                                                       (x0, y1), (x0, y1), (x0, y0)]}).draw(shader)
        blf.size(0, 14 * context.preferences.system.ui_scale)
        blf.enable(0, blf.SHADOW)
        ink = 1 if painting or settings.group_opacity < 0.5 else 0  # white on the texture, black on groups
        blf.shadow(0, 5, 1 - ink, 1 - ink, 1 - ink, 1)
        blf.color(0, ink, ink, ink, 1)
        for g in found:
            (x, y), = to_px([g["at"]])
            w, h = blf.dimensions(0, g["name"])
            blf.position(0, x - w / 2, y - h / 2, 0)
            blf.draw(0, g["name"])
    finally:
        blf.disable(0, blf.SHADOW)
        gpu.state.blend_set('NONE')


def redraw(_settings=None, _context=None):
    global _stale
    _stale = True
    _tag_redraw()


@persistent
def _changed(*_):
    global _stale
    _stale = True


HANDLERS = ("depsgraph_update_post", "undo_post", "redo_post", "load_post")


def register():
    global _handle
    for name in HANDLERS:
        getattr(bpy.app.handlers, name).append(_changed)
    if not bpy.app.background:
        _handle = bpy.types.SpaceImageEditor.draw_handler_add(draw, (), 'WINDOW', 'POST_PIXEL')


def unregister():
    global _handle, _stale
    if bpy.app.timers.is_registered(_refresh):
        bpy.app.timers.unregister(_refresh)
    for name in HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if _changed in handlers:
            handlers.remove(_changed)
    if _handle is not None:
        bpy.types.SpaceImageEditor.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
    _cache.clear()
    _stale = True
