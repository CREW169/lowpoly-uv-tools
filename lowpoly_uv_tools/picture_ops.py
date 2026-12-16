# SPDX-License-Identifier: GPL-3.0-or-later
"""The one-click button, the layout picture, and object colors in the 3D View."""

import hashlib
import os
import struct
import zlib

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty

from . import atlas, atlas_ops, overlay, picture
from .operators import TEXTURE_SIZES, LPUV_OT_setup
from .uv_core import UVToolError

HASH = "lpuv_sha1"  # checksum stored with every picture we make, to notice later painting


def _sign(png):
    """PNG bytes with their own checksum added as a text chunk."""
    body = b"tEXt" + HASH.encode() + b"\0" + hashlib.sha1(png).hexdigest().encode()
    chunk = struct.pack(">I", len(body) - 4) + body + struct.pack(">I", zlib.crc32(body))
    return png[:-12] + chunk + png[-12:]  # the last 12 bytes are the IEND chunk


def _is_untouched(path):
    """True if this PNG is one of our pictures and nobody has changed it since."""
    with open(path, "rb") as f:
        data = f.read()
    at = data.rfind(b"tEXt" + HASH.encode() + b"\0")
    if at < 0:
        return False
    start, size = at - 4, 12 + struct.unpack(">I", data[at - 4:at])[0]
    digest = data[at + 5 + len(HASH):start + size - 4]
    return hashlib.sha1(data[:start] + data[start + size:]).hexdigest().encode() == digest


def _replaceable(img):
    """True if an image is our own picture without any painting on it."""
    if img.get(HASH) is None or img.is_dirty:
        return False
    if img.packed_file is not None:
        return hashlib.sha1(img.packed_file.data).hexdigest() == img[HASH]
    path = bpy.path.abspath(img.filepath_raw) if img.filepath_raw else ""
    return not os.path.exists(path) or _is_untouched(path)


def _pack(img):
    img.pack()
    img[HASH] = hashlib.sha1(img.packed_file.data).hexdigest()


def _write_image(name, pixels):
    """Put pixels into an image and, if the .blend is saved, into a PNG next to it.

    A picture that was painted on since we made it is never overwritten.
    Returns (image, file path or None).
    """
    h, w = pixels.shape[:2]
    rgba = np.ones((h, w, 4), dtype=np.float32)
    rgba[:, :, :3] = pixels
    old = bpy.data.images.get(name)
    if old is not None:
        keep = not _replaceable(old)
        old.name = name + "_old"
        if keep:
            LPUV_OT_setup._keep(old, [])
            old = None
    img = bpy.data.images.new(name, w, h, alpha=False)
    img.pixels.foreach_set(rgba.ravel())
    img.update()
    if old is not None:
        old.user_remap(img)  # editors showing the previous picture now show this one
        bpy.data.images.remove(old)
    if not bpy.data.filepath:
        _pack(img)
        return img, None
    blend = os.path.splitext(os.path.basename(bpy.data.filepath))[0]
    base = os.path.join(os.path.dirname(bpy.data.filepath), f"{blend}_{name.replace(' ', '_')}")
    path, n = base + ".png", 2
    while os.path.exists(path) and not _is_untouched(path):
        path, n = f"{base}_{n}.png", n + 1
    img.filepath_raw = path
    img.file_format = 'PNG'
    try:
        img.save()
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "wb") as f:
            f.write(_sign(data))
    except (RuntimeError, OSError) as ex:
        img.filepath_raw = ""
        _pack(img)
        raise UVToolError(f"Layout done, but the picture could not be saved to {path}: {ex}") from ex
    img[HASH] = "file"
    return img, path


def make_pictures(context, size):
    """Write 'UV Picture' and 'UV Color Map'. Returns the paths (or None if only in the .blend)."""
    objs = overlay.texture_group(context)
    if not objs:
        raise UVToolError("No layout yet: press One Click or Match Model first")
    meshes = [md for md in map(atlas.load, objs) if md.faces]
    _, sheet = _write_image("UV Picture", picture.overview(meshes, size))
    _, square = _write_image("UV Color Map", picture.texture_map(meshes, size))
    return sheet, square


def _saved_message(sheet, square):
    if sheet is None:
        return "pictures 'UV Picture' and 'UV Color Map' are in this file (save the .blend to also get PNGs)"
    return f"saved {os.path.basename(sheet)} and {os.path.basename(square)} next to the .blend"


def color_objects(context, show=True):
    """Give the objects their group color; show it in the Solid 3D views, or go back to materials."""
    if show:
        for k, o in enumerate(overlay.texture_group(context)):
            o.color = (*picture.object_color(k), 1)
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                shading = area.spaces.active.shading
                if show:
                    shading.color_type = 'OBJECT'
                elif shading.color_type == 'OBJECT':
                    shading.color_type = 'MATERIAL'


def find_head(objs):
    """The head by name, else the object that reaches highest."""
    named = [o for o in objs if atlas.body_part(o.name) == "head"]
    return max(named or objs, key=lambda o: (max((o.matrix_world @ v.co).z for v in o.data.vertices)
                                             if o.data.vertices else float("-inf")))


def _has_texture(mat):
    return mat is not None and mat.node_tree is not None and any(
        n.type == 'TEX_IMAGE' and n.image for n in mat.node_tree.nodes)


def _share_material(context, objs, head, size):
    """Objects without any material get the texture; objects that have one are left alone."""
    mats = [m for o in [head] + objs for m in o.data.materials if _has_texture(m)]
    bare = [o for o in objs if not any(o.data.materials)]
    if not bare:
        return
    if mats:
        mat = mats[0]
    else:
        image = LPUV_OT_setup._image(f"{head.name}_ColorGrid", size, [])
        mat = LPUV_OT_setup._material(f"{head.name}_UV", image, [])
    for o in bare:
        if len(o.data.materials):
            o.data.materials[0] = mat
        else:
            o.data.materials.append(mat)


def _show_texture(context, head):
    """Show the head's texture in the UV Editors, so the layout sits on the right image."""
    for mat in head.data.materials:
        if _has_texture(mat):
            node = next(n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image)
            for window in context.window_manager.windows:
                for area in window.screen.areas:
                    space = area.spaces.active
                    if area.type == 'IMAGE_EDITOR' and space.mode == 'UV' and not space.use_image_pin:
                        space.image = node.image
                        space.use_image_pin = False  # setting the image pins it
            return


class LPUV_OT_one_click(atlas_ops._LayoutProps, bpy.types.Operator):
    """Do everything at once: unwrap the whole character to match the model, give the head extra
detail, lay out the texture grouped by object, and make the picture.
Uses the selected objects, or all visible meshes if fewer than two are selected.
Starts over: UVs and density set before are replaced"""
    bl_idname = "lowpoly_uv.one_click"
    bl_label = "One Click: Layout + Picture"
    bl_options = {'REGISTER', 'UNDO'}

    front_bias: FloatProperty(name="Prefer Front/Back", default=0.25, min=0.0, max=1.0)
    use_seams: BoolProperty(name="Cut at My Seams", default=False)
    head_density: FloatProperty(name="Head Detail", default=2.0, min=0.1, max=8.0)

    @classmethod
    def poll(cls, context):
        if not any(o.type == 'MESH' for o in context.scene.objects):
            cls.poll_message_set("There are no mesh objects in this scene")
            return False
        return True

    def execute(self, context):
        was_edit = context.mode == 'EDIT_MESH'
        if was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            return self._run(context)
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        finally:
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')

    def _run(self, context):
        objs = [o for o in context.selected_objects if o.type == 'MESH']
        if len(objs) < 2:
            objs = [o for o in context.view_layer.objects if o.type == 'MESH' and o.visible_get()]
        if not objs:
            raise UVToolError("No visible mesh objects: show or select the character's parts")
        groups = {o.get(atlas_ops.GROUP) for o in objs} - {None}
        chosen = set(objs)
        # scene order, one object per mesh, plus everything already sharing the texture
        unique, seen = [], set()
        for o in context.scene.objects:
            if o.type == 'MESH' and (o in chosen or o.get(atlas_ops.GROUP) in groups) \
                    and len(o.data.polygons) and o.data not in seen:
                if o.library or o.data.library:
                    raise UVToolError(f"'{o.name}' is linked from another file and can't be changed")
                seen.add(o.data)
                unique.append(o)
        if not unique:
            raise UVToolError("The objects have no faces")
        size = int(self.size)
        head = find_head(unique)
        meshes, before = atlas_ops.load_all(unique)
        for md in meshes:
            for f in md.faces:
                f.density = self.head_density if md.obj == head and len(unique) > 1 else 1.0
            atlas.project_views(md, range(len(md.faces)), self.front_bias, self.use_seams)
        options = self.layout_options()
        stats = atlas_ops.relayout(context, meshes, before, **options)
        _share_material(context, unique, head, size)
        _show_texture(context, head)
        active = context.view_layer.objects.active
        if active is None or active.get(atlas_ops.GROUP) != head[atlas_ops.GROUP]:
            context.view_layer.objects.active = head
        context.scene.lowpoly_uv.show_groups = True
        color_objects(context)
        overlay.redraw()
        msg = atlas_ops._summary(stats, size)
        if len(unique) > 1:
            msg += f"; '{head.name}' has {self.head_density:g}x detail"
        if options["arrange"] == 'BODY' and not stats["body"]:
            msg += "; part names not recognized, so the tightest layout was used"
        try:
            msg += "; " + _saved_message(*make_pictures(context, size))
        except UVToolError as ex:
            self.report({'WARNING'}, str(ex))
        atlas_ops._report(self, context, meshes, msg)
        return {'FINISHED'}


class LPUV_OT_picture(bpy.types.Operator):
    """Draw the current layout as a picture: the texture colored by object and by view, and the
model from the front and back. Also makes a color map exactly as large as the texture"""
    bl_idname = "lowpoly_uv.picture"
    bl_label = "Update Picture"
    bl_options = {'REGISTER'}

    size: EnumProperty(name="Texture Size", items=TEXTURE_SIZES, default="512")

    def execute(self, context):
        try:
            msg = _saved_message(*make_pictures(context, int(self.size)))
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        self.report({'INFO'}, msg[0].upper() + msg[1:])
        return {'FINISHED'}


class LPUV_OT_color_model(bpy.types.Operator):
    """Show the object colors on the model in Solid view, or go back to the material colors"""
    bl_idname = "lowpoly_uv.color_model"
    bl_label = "Color Model by Object"
    bl_options = {'REGISTER', 'UNDO'}

    show: BoolProperty(name="Show", default=True)

    def execute(self, context):
        if self.show and not overlay.texture_group(context):
            self.report({'ERROR'}, "No layout yet: press One Click or Match Model first")
            return {'CANCELLED'}
        color_objects(context, self.show)
        return {'FINISHED'}


classes = (LPUV_OT_one_click, LPUV_OT_picture, LPUV_OT_color_model)
