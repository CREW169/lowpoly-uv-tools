# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators for Match Model, Fill Texture, Density and Check, plus multi-object undo."""

import uuid

import bmesh
import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty

from . import atlas
from . import uv_core as core
from .operators import TEXTURE_SIZES
from .uv_core import UVToolError

GROUP = "lpuv_texture"  # object custom property: id of the texture the object was laid out in

SCOPES = [
    ('GROUP', "Whole Texture", "Selected objects plus every object already laid out with them, "
                               "so nothing in the texture can overlap"),
    ('SELECTED', "Selected Only", "Only the selected objects; they start a texture of their own"),
]
ARRANGE = [
    ('BODY', "Body", "Head in a column on the left, then feet, legs, hands, hips, chest, arms and neck, each in "
                     "a fixed place. Parts are recognized by object name; otherwise Tightest is used"),
    ('TIGHT', "Tightest", "Put the objects wherever they fit best"),
]


# ---------------------------------------------------------------------------
# Which objects / faces
# ---------------------------------------------------------------------------

def selected_meshes(context):
    objs = list(context.objects_in_mode) if context.mode == 'EDIT_MESH' else []
    objs += [o for o in context.selected_objects if o not in objs]
    active = context.view_layer.objects.active
    if not objs and active is not None:
        objs = [active]
    return [o for o in objs if o.type == 'MESH']


def texture_objects(context, scope='GROUP'):
    """Objects sharing the texture, one per mesh (linked duplicates share their UVs)."""
    objs = selected_meshes(context)
    if scope == 'GROUP':
        ids = {o.get(GROUP) for o in objs} - {None}
        objs += [o for o in context.scene.objects
                 if o.type == 'MESH' and o.get(GROUP) in ids and o not in objs]
    unique, seen = [], set()
    for o in objs:
        if o.data not in seen:
            seen.add(o.data)
            unique.append(o)
    for o in unique:
        if o.data.library or o.library:
            raise UVToolError(f"'{o.name}' is linked from another file and can't be changed")
    return unique


def selected_face_ids(context, obj):
    """Faces the user means: UV selection in the UV Editor, mesh selection elsewhere."""
    if not obj.data.is_editmode:
        return None  # whole object
    bm = bmesh.from_edit_mesh(obj.data)
    space = context.space_data
    if space is not None and space.type == 'IMAGE_EDITOR':
        ids = [f.index for f in core.uv_selected_faces(bm, context.tool_settings.use_uv_select_sync)]
        if ids:
            return ids
    return [f.index for f in bm.faces if f.select and not f.hide]


def _targets(context):
    """[(object, face ids)] for the current selection."""
    out, seen = [], set()
    for o in selected_meshes(context):
        if o.data in seen:
            continue
        seen.add(o.data)
        ids = selected_face_ids(context, o)
        if ids is None:
            ids = list(range(len(o.data.polygons)))
        if ids:
            out.append((o, ids))
    return out


# ---------------------------------------------------------------------------
# Undo across objects
#
# In Edit Mode, Blender's undo only restores the meshes being edited, but a layout also moves
# the UVs of the other objects in the texture. Every layout gets a number, stored on the faces
# (so undo restores it); after an undo/redo the other objects are brought to the same number.
# ---------------------------------------------------------------------------

_history = {}  # rev -> {"prev": rev, "before": {mesh name: state}, "after": {...}}


def _rev_of(me):
    if me.is_editmode:
        bm = bmesh.from_edit_mesh(me)
        layer = bm.faces.layers.int.get(atlas.REV)
        return next((f[layer] for f in bm.faces), 0) if layer else 0
    attr = me.attributes.get(atlas.REV)
    return attr.data[0].value if attr and len(attr.data) else 0


def _set_rev(me, rev):
    if me.is_editmode:
        bm = bmesh.from_edit_mesh(me)
        layer = bm.faces.layers.int.get(atlas.REV) or bm.faces.layers.int.new(atlas.REV)
        for f in bm.faces:
            f[layer] = rev
        return
    attr = me.attributes.get(atlas.REV) or me.attributes.new(atlas.REV, 'INT', 'FACE')
    attr.data.foreach_set("value", [rev] * len(attr.data))


def _state(md):
    return [(f.density, f.view, [tuple(uv) for uv in f.uv]) for f in md.faces]


def _restore(obj, state, rev):
    from mathutils import Vector
    md = atlas.load(obj)
    if len(md.faces) != len(state) or any(len(f.uv) != len(s[2]) for f, s in zip(md.faces, state)):
        return
    for f, (density, view, uvs) in zip(md.faces, state):
        f.density, f.view, f.uv = density, view, [Vector(uv) for uv in uvs]
    atlas.store(md)
    _set_rev(obj.data, rev)


@persistent
def sync_after_undo(scene, *_):
    context = bpy.context
    if context.mode != 'EDIT_MESH' or not _history:
        return
    editing = next((o for o in context.objects_in_mode if o.get(GROUP)), None)
    if editing is None:
        return
    want = _rev_of(editing.data)
    for obj in context.scene.objects:
        if obj.type != 'MESH' or obj.data.is_editmode or obj.get(GROUP) != editing.get(GROUP):
            continue
        have = _rev_of(obj.data)
        if have == want:
            continue
        name, rev, state = obj.data.name, have, None
        while rev != want and rev in _history:
            state = _history[rev]["before"].get(name, state)
            rev = _history[rev]["prev"]
        if rev != want:
            state = _history.get(want, {}).get("after", {}).get(name)
        if state is not None:
            _restore(obj, state, want)


# ---------------------------------------------------------------------------
# The shared work
# ---------------------------------------------------------------------------

def relayout(context, meshes, before, scope='GROUP', **options):
    """Lay out and write back. `before` holds the meshes' states from before any change."""
    stats = atlas.layout(meshes, **options)
    group = next((md.obj.get(GROUP) for md in meshes if md.obj.get(GROUP)), None)
    if group is None or scope == 'SELECTED':
        group = uuid.uuid4().hex[:8]
    prev = _rev_of(meshes[0].obj.data)
    rev = (uuid.uuid4().int & 0x3FFFFFFF) | 1
    for md in meshes:
        atlas.store(md)
        _set_rev(md.obj.data, rev)
        md.obj[GROUP] = group
    _history[rev] = {"prev": prev, "before": before,
                     "after": {md.obj.data.name: _state(md) for md in meshes}}
    while len(_history) > 256:
        del _history[next(iter(_history))]
    return stats


def load_all(objs):
    meshes = [atlas.load(o) for o in objs]
    return meshes, {md.obj.data.name: _state(md) for md in meshes}


def _summary(stats, size):
    return (f"{stats['islands']} islands of {stats['objects']} object(s) fill "
            f"{stats['used'] * 100:.0f}% of the {size}px texture")


def _warnings(context, meshes):
    out = []
    datas = {md.obj.data for md in meshes}
    mirrored = [md.obj.name for md in meshes
                if any(m.type == 'MIRROR' and m.show_viewport for m in md.obj.modifiers)]
    if mirrored:
        out.append("apply the Mirror modifier to give both halves their own texture: " + ", ".join(mirrored))
    copies = [o.name for o in context.scene.objects if o.type == 'MESH' and o.data in datas
              and o not in [md.obj for md in meshes]]
    if copies:
        out.append("these share a mesh, so also a texture area: " + ", ".join(copies))
    return out


def _report(op, context, meshes, msg):
    warnings = _warnings(context, meshes)
    op.report({'WARNING'} if warnings else {'INFO'}, "; ".join([msg] + warnings))


class _MeshPoll:
    @classmethod
    def poll(cls, context):
        if not selected_meshes(context):
            cls.poll_message_set("Select one or more mesh objects")
            return False
        return True


class _LayoutProps:
    size: EnumProperty(name="Texture Size", items=TEXTURE_SIZES, default="512",
                       description="Used to convert the pixel margins to UV units")
    gap: IntProperty(name="Face Margin (px)", default=4, min=0, max=64,
                     description="Gap between the islands of one object, and to the texture border")
    object_gap: IntProperty(name="Object Margin (px)", default=8, min=0, max=128,
                            description="Gap between different objects (never less than Face Margin)")
    scope: EnumProperty(name="Lay Out", items=SCOPES, default='GROUP')
    arrange: EnumProperty(name="Arrange", items=ARRANGE, default='BODY')

    def layout_options(self):
        return {"size": int(self.size), "gap": self.gap, "object_gap": self.object_gap,
                "arrange": self.arrange}


class LPUV_OT_match_model(_MeshPoll, _LayoutProps, bpy.types.Operator):
    """Unwrap like photos taken straight from the front, back, sides, top and bottom: every face
keeps the shape and rotation you see in that view. Object Mode: whole objects. Edit Mode: selected faces"""
    bl_idname = "lowpoly_uv.match_model"
    bl_label = "Match Model"
    bl_options = {'REGISTER', 'UNDO'}

    front_bias: FloatProperty(name="Prefer Front/Back", default=0.25, min=0.0, max=1.0,
                              description="Higher: more of the slanted faces join the front and back photos")
    use_seams: BoolProperty(name="Cut at My Seams", default=False,
                            description="Also split the photos along seams you marked by hand")

    def execute(self, context):
        try:
            targets = _targets(context)
            if not targets:
                raise UVToolError("No faces selected: select the faces to unwrap")
            objs = texture_objects(context, self.scope)
            meshes, before = load_all(objs)
            by_data = {md.obj.data: md for md in meshes}
            for obj, ids in targets:
                md = by_data[obj.data]
                if len(ids) < len(md.faces):
                    # keep the new islands clear of the ones that stay
                    rest = set(range(len(md.faces))) - set(ids)
                    far = max(uv.x for i in rest for uv in md.faces[i].uv) + 1
                else:
                    far = 0
                atlas.project_views(md, ids, self.front_bias, self.use_seams)
                for i in ids:
                    for uv in md.faces[i].uv:
                        uv.x += far
            stats = relayout(context, meshes, before, self.scope, **self.layout_options())
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        _report(self, context, meshes, "Unwrapped to match the model: " + _summary(stats, self.size))
        return {'FINISHED'}


class LPUV_OT_fill_texture(_MeshPoll, _LayoutProps, bpy.types.Operator):
    """Arrange the faces of all selected objects to fill the texture without overlaps. All objects
get the same texture scale (times their Density) and each object's faces stay together"""
    bl_idname = "lowpoly_uv.fill_texture"
    bl_label = "Fill Texture"
    bl_options = {'REGISTER', 'UNDO'}

    upright: BoolProperty(name="Upright", default=True,
                          description="Turn (and un-mirror) islands so they stand like the model")

    def execute(self, context):
        try:
            meshes, before = load_all(texture_objects(context, self.scope))
            stats = relayout(context, meshes, before, self.scope, orient=self.upright,
                             **self.layout_options())
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        _report(self, context, meshes, _summary(stats, self.size))
        return {'FINISHED'}


def apply_density(context, value, options):
    """Set the density of the selection; re-lay out the texture if it already has a layout."""
    targets = _targets(context)
    if not targets:
        raise UVToolError("Nothing selected: select an object, or faces in Edit Mode")
    objs = texture_objects(context)
    laid_out = any(o.get(GROUP) for o, _ in targets)
    if not laid_out:
        objs = [o for o, _ in targets]
    meshes, before = load_all(objs)
    by_data = {md.obj.data: md for md in meshes}
    count = 0
    for obj, ids in targets:
        for i in ids:
            by_data[obj.data].faces[i].density = value
        count += len(ids)
    if laid_out:
        relayout(context, meshes, before, **options)
    else:
        for md in meshes:
            atlas.store(md, uvs=False)
    return count, laid_out


_shown_density = 1.0


def read_density(context):
    """Density of the first selected face (for the slider, which asks on every redraw)."""
    global _shown_density
    if not core.tool_running():
        _shown_density = _read_density(context)
    return _shown_density


def _read_density(context):
    for obj in selected_meshes(context):
        me = obj.data
        if me.is_editmode:
            ids = selected_face_ids(context, obj)
            if not ids:
                continue
            bm = bmesh.from_edit_mesh(me)
            layer = bm.faces.layers.float.get(atlas.DENSITY)
            bm.faces.ensure_lookup_table()
            return (bm.faces[ids[0]][layer] if layer else 0.0) or 1.0
        attr = me.attributes.get(atlas.DENSITY)
        return (attr.data[0].value if attr and len(attr.data) else 0.0) or 1.0
    return 1.0


class LPUV_OT_set_density(_MeshPoll, _LayoutProps, bpy.types.Operator):
    """Set the texture density of the selected objects (Object Mode) or faces (Edit Mode)"""
    bl_idname = "lowpoly_uv.set_density"
    bl_label = "Set Density"
    bl_options = {'REGISTER', 'UNDO'}

    density: FloatProperty(name="Density", default=1.0, min=0.1, max=8.0)

    def execute(self, context):
        try:
            count, laid_out = apply_density(context, self.density, self.layout_options())
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        self.report({'INFO'}, f"Density {self.density:.2f}x on {count} face(s)"
                    + ("" if laid_out else "; press Fill Texture to apply it"))
        return {'FINISHED'}


class LPUV_OT_equalize(_MeshPoll, bpy.types.Operator):
    """Give all selected islands the same pixel density (pixels per size on the model). They are
resized in place. Edit Mode: islands with a selected face. Object Mode: all islands"""
    bl_idname = "lowpoly_uv.equalize"
    bl_label = "Equalize Density"
    bl_options = {'REGISTER', 'UNDO'}

    size: EnumProperty(name="Texture Size", items=TEXTURE_SIZES, default="512",
                       description="Only used to look for overlaps afterwards")

    def execute(self, context):
        try:
            targets = _targets(context)
            if context.mode == 'EDIT_MESH':  # objects that are not being edited have no selected faces
                targets = [(o, ids) for o, ids in targets if o.data.is_editmode]
            if not any(ids for _, ids in targets):
                raise UVToolError("No faces selected: select the islands to equalize")
            meshes, _ = load_all(texture_objects(context))
            number = {md.obj.data: m for m, md in enumerate(meshes)}
            old = atlas.find_problems(meshes, int(self.size))
            done, skipped = atlas.equalize(meshes, {number[o.data]: ids for o, ids in targets})
            if not done:
                raise UVToolError("Select faces of at least two unwrapped islands")
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        for m in {m for m, _ in done}:
            atlas.store(meshes[m])
        msg = f"{len(done)} islands now have the same pixel density"
        notes = [f"{skipped} without usable UVs skipped"] if skipped else []
        new = atlas.find_problems(meshes, int(self.size))
        if any(new[k] - old[k] for k in ("overlapping", "outside")):
            notes.append("some now overlap or stick out: press Fill Texture to make room")
        self.report({'WARNING'} if notes else {'INFO'}, "; ".join([msg] + notes))
        return {'FINISHED'}


class LPUV_OT_check(_MeshPoll, bpy.types.Operator):
    """Look for overlapping, mirrored, collapsed or out-of-texture faces in all objects of this
texture. In Edit Mode the faces found are selected"""
    bl_idname = "lowpoly_uv.check"
    bl_label = "Check UVs"
    bl_options = {'REGISTER', 'UNDO'}

    size: EnumProperty(name="Texture Size", items=TEXTURE_SIZES, default="512")

    def execute(self, context):
        try:
            meshes, _ = load_all(texture_objects(context))
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        problems = {k: v for k, v in atlas.find_problems(meshes, int(self.size)).items() if v}
        if not problems:
            self.report({'INFO'}, f"No problems in {sum(len(md.faces) for md in meshes)} faces "
                        f"of {len(meshes)} object(s)")
            return {'FINISHED'}
        found = set().union(*problems.values())
        sync = context.tool_settings.use_uv_select_sync
        for m, md in enumerate(meshes):
            if md.obj.data.is_editmode:
                bm = bmesh.from_edit_mesh(md.obj.data)
                bm.faces.ensure_lookup_table()
                core.set_uv_selection(bm, [bm.faces[i] for k, i in found if k == m], sync)
                bmesh.update_edit_mesh(md.obj.data)
        names = sorted({meshes[m].obj.name for m, _ in found})
        self.report({'WARNING'}, ", ".join(f"{len(v)} {k}" for k, v in problems.items())
                    + " face(s) in " + ", ".join(names))
        return {'FINISHED'}


classes = (LPUV_OT_match_model, LPUV_OT_fill_texture, LPUV_OT_set_density, LPUV_OT_equalize, LPUV_OT_check)
HANDLERS = (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post)


def register():
    for h in HANDLERS:
        h.append(sync_after_undo)


def unregister():
    for h in HANDLERS:
        if sync_after_undo in h:
            h.remove(sync_after_undo)
    _history.clear()
