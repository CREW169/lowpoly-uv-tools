# SPDX-License-Identifier: GPL-3.0-or-later
"""Low Poly UV Tools: a UV Editor sidebar for a quick low-poly UV workflow.

Seams stay manual: mark them yourself (Edge > Mark Seam), unwrap, then use the panel.
"""

if "bpy" in locals():
    import importlib
    importlib.reload(uv_core)  # noqa: F821
    importlib.reload(operators)  # noqa: F821

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty, IntProperty, PointerProperty

from . import operators, uv_core  # noqa: F401
from .operators import FOLLOW_MODES, PACK_SHAPES, REGION_ITEMS, TEXTURE_SIZES


class LPUV_Settings(bpy.types.PropertyGroup):
    texture_size: EnumProperty(name="Size", items=TEXTURE_SIZES, default="512",
                               description="Texture size in pixels (also used for the pack margin)")
    follow_mode: EnumProperty(name="Mode", items=FOLLOW_MODES, default='LENGTH_AVERAGE',
                              description="Edge length mode for Follow Active Quads")
    mirror_x: BoolProperty(name="Mirror X", default=False,
                           description="Targets are mirrored across the object's local X axis")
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


class LPUV_PT_panel(bpy.types.Panel):
    bl_label = "Low Poly UV"
    bl_idname = "LPUV_PT_panel"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "Low Poly UV"

    @classmethod
    def poll(cls, context):
        return context.space_data.mode == 'UV'

    def draw(self, context):
        s = context.scene.lowpoly_uv
        layout = self.layout

        box = layout.box()
        box.label(text="1. Setup", icon='MATERIAL')
        box.prop(s, "texture_size")
        op = box.operator("lowpoly_uv.setup", icon='TEXTURE')
        op.size = s.texture_size

        layout.label(text="Mark seams by hand, then Unwrap", icon='INFO')

        box = layout.box()
        box.label(text="2. Straighten", icon='MESH_PLANE')
        box.prop(s, "follow_mode")
        op = box.operator("lowpoly_uv.straighten_follow", icon='UV_FACESEL')
        op.mode = s.follow_mode

        box = layout.box()
        box.label(text="3. Copy to Matching", icon='DUPLICATE')
        row = box.row(align=True)
        row.prop(s, "mirror_x", toggle=True)
        row.prop(s, "flip_u", toggle=True)
        op = box.operator("lowpoly_uv.copy_matching", icon='PASTEDOWN')
        op.mirror_x, op.flip_u = s.mirror_x, s.flip_u

        box = layout.box()
        box.label(text="4. Pack", icon='PACKAGE')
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


classes = (LPUV_Settings, *operators.classes, LPUV_PT_panel)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.lowpoly_uv = PointerProperty(type=LPUV_Settings)


def unregister():
    del bpy.types.Scene.lowpoly_uv
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
