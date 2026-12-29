# SPDX-License-Identifier: GPL-3.0-or-later
"""Low Poly UV Tools: a sidebar (UV Editor and 3D View) for low-poly texturing.

Match Model unwraps like straight-on photos, Fill Texture lays out a whole character without
overlaps, Density gives chosen parts more pixels. The Manual Tools work on islands you seam yourself.
"""

if "bpy" in locals():
    import importlib
    importlib.reload(uv_core)  # noqa: F821
    importlib.reload(operators)  # noqa: F821
    importlib.reload(atlas)  # noqa: F821
    importlib.reload(atlas_ops)  # noqa: F821
    importlib.reload(picture)  # noqa: F821
    importlib.reload(overlay)  # noqa: F821
    importlib.reload(picture_ops)  # noqa: F821

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty)

from . import atlas, atlas_ops, operators, overlay, picture, picture_ops, uv_core  # noqa: F401
from .operators import FOLLOW_MODES, PACK_SHAPES, REGION_ITEMS, TEXTURE_SIZES


def _get_density(self):
    return atlas_ops.read_density(bpy.context)


def _set_density(self, value):
    try:
        atlas_ops.apply_density(bpy.context, value, {
            "size": int(self.texture_size), "gap": self.face_gap, "object_gap": self.object_gap,
            "thorough": False, "arrange": self.arrange})
    except uv_core.UVToolError as ex:
        print("Low Poly UV:", ex)  # a slider can't show an error; the buttons do


class LPUV_Settings(bpy.types.PropertyGroup):
    texture_size: EnumProperty(name="Size", items=TEXTURE_SIZES, default="512",
                               description="Texture size in pixels (also used for the pack margin)")
    face_gap: IntProperty(name="Face Margin", default=4, min=0, max=64, subtype='PIXEL',
                          description="Gap between the islands of one object, and to the texture border")
    object_gap: IntProperty(name="Object Margin", default=8, min=0, max=128, subtype='PIXEL',
                            description="Gap between different objects (never less than Face Margin)")
    scope: EnumProperty(name="Lay Out", items=atlas_ops.SCOPES, default='GROUP')
    arrange: EnumProperty(name="Arrange", items=atlas_ops.ARRANGE, default='BODY')
    head_density: FloatProperty(name="Head Detail", default=2.0, min=0.1, max=8.0, soft_min=0.5, soft_max=4.0,
                                description="Density the One Click button gives the head")
    show_groups: BoolProperty(name="Show Groups", default=False, update=overlay.redraw,
                              description="Show every object's faces in its own color, with a frame and its "
                                          "name, in the UV Editor (while painting: only frames and names)")
    color_by: EnumProperty(name="Color By", default='OBJECT', update=overlay.redraw, items=[
        ('OBJECT', "Object", "One color per object"),
        ('VIEW', "View", "Front red, back blue, right green, left yellow, top cyan, bottom purple")])
    group_opacity: FloatProperty(name="Opacity", default=0.9, min=0.0, max=1.0, subtype='FACTOR',
                                 update=overlay.redraw, description="How strongly the groups cover the texture")
    front_bias: FloatProperty(name="Prefer Front/Back", default=0.25, min=0.0, max=1.0, subtype='FACTOR',
                              description="Higher: more of the slanted faces join the front and back photos")
    use_seams: BoolProperty(name="Cut at My Seams", default=False,
                            description="Also split the photos along seams you marked by hand")
    upright: BoolProperty(name="Upright", default=True,
                          description="Turn (and un-mirror) islands so they stand like the model")
    density: FloatProperty(name="Density", min=0.1, max=8.0, soft_min=0.25, soft_max=4.0, step=10,
                           get=_get_density, set=_set_density,
                           description="Texture detail of the selected objects (Object Mode) or faces "
                                       "(Edit Mode). 2 = twice the pixels in each direction. The texture is "
                                       "laid out again, so everything else gets a little smaller")
    follow_mode: EnumProperty(name="Mode", items=FOLLOW_MODES, default='LENGTH_AVERAGE',
                              description="Edge length mode for Follow Active Quads")
    mirror_x: BoolProperty(name="Mirror X", default=False,
                           description="Force a mirrored match (off: mirrored parts are detected automatically)")
    flip_u: BoolProperty(name="Flip U", default=False,
                         description="Flip the copied UVs horizontally")
    pack_region: EnumProperty(name="Region", items=REGION_ITEMS, default='FULL')
    custom_min: FloatVectorProperty(name="Min", size=2, default=(0.0, 0.0), soft_min=0.0, soft_max=1.0)
    custom_max: FloatVectorProperty(name="Max", size=2, default=(1.0, 1.0), soft_min=0.0, soft_max=1.0)
    margin_px: IntProperty(name="Margin (px)", default=4, min=0, max=128,
                           description="Gap between islands and to the region border, in pixels")
    pack_rotate: BoolProperty(name="Rotate", default=True,
                              description="Allow 90° rotations (square regions only)")
    pack_shape: EnumProperty(name="Shape", items=PACK_SHAPES, default='AABB')


class _MainPanel:
    bl_label = "Low Poly UV"
    bl_region_type = 'UI'
    bl_category = "Low Poly UV"

    def draw(self, context):
        s = context.scene.lowpoly_uv
        layout = self.layout

        def with_layout(op):
            op.size, op.gap, op.object_gap, op.scope = s.texture_size, s.face_gap, s.object_gap, s.scope
            op.arrange = s.arrange
            return op

        box = layout.box()
        col = box.column()
        col.scale_y = 1.5
        op = with_layout(col.operator("lowpoly_uv.one_click", icon='SHADERFX'))
        op.front_bias, op.use_seams, op.head_density = s.front_bias, s.use_seams, s.head_density
        box.prop(s, "head_density", slider=True)

        box = layout.box()
        row = box.row()
        row.prop(s, "show_groups", icon='GROUP_UVS')
        row.operator("lowpoly_uv.picture", icon='IMAGE_DATA').size = s.texture_size
        if s.show_groups:
            box.row().prop(s, "color_by", expand=True)
            box.prop(s, "group_opacity", slider=True)
        row = box.row(align=True)
        row.operator("lowpoly_uv.color_model", icon='SHADING_SOLID').show = True
        row.operator("lowpoly_uv.color_model", text="", icon='X').show = False

        box = layout.box()
        box.label(text="1. Setup", icon='MATERIAL')
        box.prop(s, "texture_size")
        box.operator("lowpoly_uv.setup", icon='TEXTURE').size = s.texture_size

        box = layout.box()
        box.label(text="2. Unwrap", icon='VIEW_ORTHO')
        box.prop(s, "front_bias", slider=True)
        box.prop(s, "use_seams")
        op = with_layout(box.operator("lowpoly_uv.match_model", icon='MOD_UVPROJECT'))
        op.front_bias, op.use_seams = s.front_bias, s.use_seams

        box = layout.box()
        box.label(text="3. Layout", icon='PACKAGE')
        col = box.column(align=True)
        col.prop(s, "face_gap")
        col.prop(s, "object_gap")
        box.prop(s, "arrange")
        box.prop(s, "scope")
        box.prop(s, "upright")
        with_layout(box.operator("lowpoly_uv.fill_texture", icon='UV_ISLANDSEL')).upright = s.upright

        box = layout.box()
        box.label(text="4. Density of Selection", icon='TEXTURE_DATA')
        box.prop(s, "density", slider=True)
        row = box.row(align=True)
        for value in (0.5, 1.0, 1.5, 2.0):
            with_layout(row.operator("lowpoly_uv.set_density", text=f"{value:g}x")).density = value
        box.operator("lowpoly_uv.equalize", icon='MOD_LENGTH').size = s.texture_size

        layout.operator("lowpoly_uv.check", icon='CHECKMARK').size = s.texture_size


class LPUV_PT_panel(_MainPanel, bpy.types.Panel):
    bl_idname = "LPUV_PT_panel"
    bl_space_type = 'IMAGE_EDITOR'

    @classmethod
    def poll(cls, context):
        return context.space_data.mode == 'UV'


class LPUV_PT_panel_3d(_MainPanel, bpy.types.Panel):
    bl_idname = "LPUV_PT_panel_3d"
    bl_space_type = 'VIEW_3D'


class LPUV_PT_manual(bpy.types.Panel):
    bl_label = "Manual Tools"
    bl_idname = "LPUV_PT_manual"
    bl_parent_id = "LPUV_PT_panel"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        s = context.scene.lowpoly_uv
        layout = self.layout
        layout.label(text="Mark seams by hand, then Unwrap", icon='INFO')

        box = layout.box()
        box.label(text="Straighten", icon='MESH_PLANE')
        box.prop(s, "follow_mode")
        op = box.operator("lowpoly_uv.straighten_follow", icon='UV_FACESEL')
        op.mode = s.follow_mode

        box = layout.box()
        box.label(text="Copy to Matching (overlaps)", icon='DUPLICATE')
        row = box.row(align=True)
        row.prop(s, "mirror_x", toggle=True)
        row.prop(s, "flip_u", toggle=True)
        op = box.operator("lowpoly_uv.copy_matching", icon='PASTEDOWN')
        op.mirror_x, op.flip_u = s.mirror_x, s.flip_u

        box = layout.box()
        box.label(text="Pack into Region", icon='PACKAGE')
        box.prop(s, "pack_region")
        if s.pack_region == 'CUSTOM':
            col = box.column(align=True)
            col.prop(s, "custom_min")
            col.prop(s, "custom_max")
        box.prop(s, "pack_shape")
        row = box.row(align=True)
        row.prop(s, "margin_px")
        row.prop(s, "pack_rotate", toggle=True)
        op = box.operator("lowpoly_uv.pack_region", icon='UV_ISLANDSEL')
        op.region, op.margin_px, op.size = s.pack_region, s.margin_px, s.texture_size
        op.rotate, op.shape = s.pack_rotate, s.pack_shape
        op.custom_min, op.custom_max = s.custom_min, s.custom_max


classes = (LPUV_Settings, *operators.classes, *atlas_ops.classes, *picture_ops.classes,
           LPUV_PT_panel, LPUV_PT_panel_3d, LPUV_PT_manual)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.lowpoly_uv = PointerProperty(type=LPUV_Settings)
    atlas_ops.register()
    overlay.register()


def unregister():
    overlay.unregister()
    atlas_ops.unregister()
    del bpy.types.Scene.lowpoly_uv
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
