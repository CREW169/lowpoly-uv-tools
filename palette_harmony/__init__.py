# SPDX-License-Identifier: GPL-3.0-or-later
"""Palette Harmony: build color palettes in the sidebar (3D View and Image/UV Editor).

Lock the colors you like, then pick from palettes that follow color theory or roll new colors.
"""

if "bpy" in locals():
    import importlib
    importlib.reload(harmony)  # noqa: F821
    importlib.reload(palette_png)  # noqa: F821

import os
import random

import bpy
import bpy.utils.previews
from bpy.props import (BoolProperty, CollectionProperty, FloatVectorProperty, IntProperty, PointerProperty,
                       StringProperty)
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import harmony, palette_png

ICON_SIZE = 64
MAX_COLORS = harmony.MAX_COLORS


# --------------------------------------------------------------------------- data

def _get_hex(self):
    return "#" + harmony.to_hex(self.color)


def _set_hex(self, value):
    color = harmony.from_hex(value)
    if color:
        self.color = color


class PALH_Color(bpy.types.PropertyGroup):
    color: FloatVectorProperty(name="Color", subtype='COLOR_GAMMA', size=3, min=0.0, max=1.0,
                               default=(0.5, 0.5, 0.5))
    lock: BoolProperty(name="Lock", default=False,
                       description="Keep this color: Harmonize and Random never change it")
    hex: StringProperty(name="Hex", get=_get_hex, set=_set_hex, description="Color code, such as #2A9D8F")


class PALH_Palette(bpy.types.PropertyGroup):
    title: StringProperty(name="Name", default="Palette", description="Also the suggested file name")
    colors: CollectionProperty(type=PALH_Color)


def _colors(pal):
    return [tuple(c.color) for c in pal.colors]


def _codes(colors):
    return "-".join(harmony.to_hex(c) for c in colors)


def _replace(pal, colors):
    pal.colors.clear()
    for c in colors[:MAX_COLORS]:
        pal.colors.add().color = c


def _loaded(op, pal, colors):
    _replace(pal, colors)
    if len(colors) > MAX_COLORS:
        op.report({'WARNING'}, f"Only the first {MAX_COLORS} of {len(colors)} colors were taken")
    else:
        op.report({'INFO'}, f"{len(colors)} colors loaded")


# --------------------------------------------------------------------------- harmony options

class _Options:
    """The palettes Harmonize last suggested. Not saved: they are quick to make again."""
    icons = None
    items = []      # (name, "RRGGBB-RRGGBB-...", icon id)
    locks = ()
    seed = 0
    auto = ""       # the palette Auto applied last

    @classmethod
    def show(cls, pal, results, seed):
        cls.icons.clear()
        start = _colors(pal)
        cls.items = [(name, _codes(colors), cls._icon(str(k), colors))
                     for k, (name, colors) in enumerate([("Before", start), *results])]
        cls.locks = tuple(c.lock for c in pal.colors)
        cls.seed = seed

    @classmethod
    def _icon(cls, key, colors):
        row = [v for i in palette_png.stripes(len(colors), ICON_SIZE) for v in (*colors[i], 1.0)]
        icon = cls.icons.new(key)
        icon.image_size = (ICON_SIZE, ICON_SIZE)
        icon.image_pixels_float = row * ICON_SIZE
        return icon.icon_id

    @classmethod
    def current(cls, pal):
        """The options, as long as the palette is still one of them with the same locks."""
        if cls.locks != tuple(c.lock for c in pal.colors):
            return []
        code = _codes(_colors(pal))
        return cls.items if any(code == item[1] for item in cls.items) else []

    @classmethod
    def clear(cls):
        cls.items, cls.locks, cls.seed, cls.auto = [], (), 0, ""


class PALH_OT_harmonize(bpy.types.Operator):
    bl_idname = "palette_harmony.harmonize"
    bl_label = "Harmonize"
    bl_description = ("Suggest palettes that follow color theory. Locked colors stay exactly as they are; "
                      "the others only change their hue")

    more: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, _context, props):
        return ("Other suggestions for the same palette, also with slightly different tones" if props.more
                else cls.bl_description)

    @classmethod
    def poll(cls, context):
        return len(context.scene.palette_harmony.colors) > 1

    def execute(self, context):
        pal = context.scene.palette_harmony
        if all(c.lock for c in pal.colors):
            self.report({'ERROR'}, "All colors are locked. Unlock the ones that may change")
            return {'CANCELLED'}
        colors, seed = _colors(pal), 0
        if self.more and _Options.current(pal):
            seed = _Options.seed + 1
            # Start from the first palette again, or repeated clicks drift away from it.
            colors = [now if c.lock else old for now, old, c in
                      zip(colors, harmony.parse_colors(_Options.items[0][1]), pal.colors)]
        results = harmony.harmonize(colors, [c.lock for c in pal.colors], seed)
        if not results:
            _Options.clear()
            self.report({'WARNING'}, "Nothing to change: the unlocked colors are greys or already match. "
                                     "Try Random Colors")
            return {'CANCELLED'}
        before = _Options.items[0] if seed else None
        _Options.show(pal, results, seed)
        if before:
            start = harmony.parse_colors(before[1])
            _Options.items[0] = ("Before", before[1], _Options._icon("before", start))
            now = _codes(_colors(pal))
            if now not in (item[1] for item in _Options.items):
                _Options.items.insert(1, ("Current", now, _Options._icon("current", _colors(pal))))
        return {'FINISHED'}


class PALH_OT_auto(bpy.types.Operator):
    bl_idname = "palette_harmony.auto"
    bl_label = "Auto"
    bl_description = ("Harmonize and use the best match: the harmony closest to your palette. "
                      "Click again for the next best one. Locked colors never change")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return PALH_OT_harmonize.poll(context)

    def execute(self, context):
        pal = context.scene.palette_harmony
        if all(c.lock for c in pal.colors):
            self.report({'ERROR'}, "All colors are locked. Unlock the ones that may change")
            return {'CANCELLED'}
        if not _Options.current(pal):
            bpy.ops.palette_harmony.harmonize()
        items = _Options.current(pal)
        choices = [item for item in items if item[0] not in {"Before", "Current"}]
        if not choices:
            self.report({'WARNING'}, "Nothing to change: the unlocked colors are greys or already match. "
                                     "Try Random Colors")
            return {'CANCELLED'}
        before = harmony.parse_colors(items[0][1])
        order = harmony.rank(before, [harmony.parse_colors(item[1]) for item in choices])
        ranked = [choices[k] for k in order]
        codes = [item[1] for item in ranked]
        now = _codes(_colors(pal))
        place = (codes.index(now) + 1) % len(codes) if now in codes and now in (codes[0], _Options.auto) else 0
        for item, color in zip(pal.colors, harmony.parse_colors(codes[place])):
            if not item.lock:
                item.color = color
        _Options.auto = codes[place]
        self.report({'INFO'}, f"{ranked[place][0]} (match {place + 1} of {len(codes)})")
        return {'FINISHED'}


class PALH_OT_use(bpy.types.Operator):
    bl_idname = "palette_harmony.use"
    bl_label = "Use Palette"
    bl_description = "Use these colors. The other suggestions stay, so you can compare"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    codes: StringProperty(options={'HIDDEN'})

    def execute(self, context):
        pal = context.scene.palette_harmony
        colors = harmony.parse_colors(self.codes)
        if len(colors) != len(pal.colors):
            return {'CANCELLED'}
        for item, color in zip(pal.colors, colors):
            if not item.lock:
                item.color = color
        return {'FINISHED'}


# --------------------------------------------------------------------------- editing

class PALH_OT_random(bpy.types.Operator):
    bl_idname = "palette_harmony.random"
    bl_label = "Random Colors"
    bl_description = "New colors for everything that is not locked, matching the locked colors"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
    seed: IntProperty(name="Seed", default=0, min=0, options={'SKIP_SAVE'},
                      description="Another number gives other colors")

    @classmethod
    def description(cls, _context, props):
        return cls.bl_description if props.index < 0 else "New random color that matches all the others"

    def invoke(self, context, _event):
        self.seed = random.randrange(1, 1_000_000)
        return self.execute(context)

    def execute(self, context):
        pal = context.scene.palette_harmony
        if not pal.colors:
            _replace(pal, [(0.5, 0.5, 0.5)] * 5)
        if self.index >= 0:
            replace = [self.index] if self.index < len(pal.colors) else []
        else:
            replace = [i for i, c in enumerate(pal.colors) if not c.lock]
        if not replace:
            self.report({'ERROR'}, "All colors are locked. Unlock the ones that may change")
            return {'CANCELLED'}
        colors = harmony.generate(_colors(pal), replace, self.seed or None)
        for i in replace:
            pal.colors[i].color = colors[i]
        return {'FINISHED'}


class PALH_OT_add(bpy.types.Operator):
    bl_idname = "palette_harmony.add"
    bl_label = "Add Color"
    bl_description = "Add a random color that matches all colors of the palette"
    bl_options = {'REGISTER', 'UNDO'}

    seed: IntProperty(name="Seed", default=0, min=0, options={'SKIP_SAVE'},
                      description="Another number gives another color")

    @classmethod
    def poll(cls, context):
        return len(context.scene.palette_harmony.colors) < MAX_COLORS

    def invoke(self, context, _event):
        self.seed = random.randrange(1, 1_000_000)
        return self.execute(context)

    def execute(self, context):
        pal = context.scene.palette_harmony
        colors = _colors(pal) + [(0.5, 0.5, 0.5)]
        pal.colors.add().color = harmony.generate(colors, [len(colors) - 1], self.seed or None)[-1]
        return {'FINISHED'}


class PALH_OT_remove(bpy.types.Operator):
    bl_idname = "palette_harmony.remove"
    bl_label = "Remove Color"
    bl_description = "Remove this color from the palette"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    index: IntProperty(options={'HIDDEN'})

    def execute(self, context):
        context.scene.palette_harmony.colors.remove(self.index)
        return {'FINISHED'}


class PALH_OT_move_up(bpy.types.Operator):
    bl_idname = "palette_harmony.move_up"
    bl_label = "Move Up"
    bl_description = "Move this color one place up (left in the PNG); the first one goes to the end"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    index: IntProperty(options={'HIDDEN'})

    def execute(self, context):
        colors = context.scene.palette_harmony.colors
        colors.move(self.index, self.index - 1 if self.index else len(colors) - 1)
        return {'FINISHED'}


# --------------------------------------------------------------------------- files and clipboard

class PALH_OT_save(bpy.types.Operator, ExportHelper):
    bl_idname = "palette_harmony.save"
    bl_label = "Save PNG"
    bl_description = "Save the palette as a 64 x 64 PNG with one stripe per color, in order"

    filename_ext = ".png"
    filter_glob: StringProperty(default="*.png", options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return len(context.scene.palette_harmony.colors) > 0

    def invoke(self, context, event):
        title = bpy.path.clean_name(context.scene.palette_harmony.title.strip()) or "Palette"
        self.filepath = os.path.join(os.path.dirname(self.filepath), title + ".png")
        return super().invoke(context, event)

    def execute(self, context):
        try:
            with open(bpy.path.abspath(self.filepath), "wb") as f:
                f.write(palette_png.encode(_colors(context.scene.palette_harmony)))
        except OSError as ex:
            self.report({'ERROR'}, f"Could not save: {ex.strerror or ex}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Saved {self.filepath}")
        return {'FINISHED'}


def read_picture(path):
    """The colors of a palette picture; ValueError if it has no clear stripes."""
    with open(path, "rb") as f:
        colors = palette_png.stored_colors(f.read())
    if colors:
        return colors
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        if not w or not h:
            raise ValueError("This is not a picture Blender can read")
        start = (h // 2) * w * 4
        row = img.pixels[start:start + w * 4]
    finally:
        bpy.data.images.remove(img)
    colors = palette_png.colors_of_row([tuple(row[i:i + 4]) for i in range(0, len(row), 4)])
    if not colors or len(colors) > MAX_COLORS:
        raise ValueError("No clear color stripes found across the middle of this picture")
    return colors


class PALH_OT_load(bpy.types.Operator, ImportHelper):
    bl_idname = "palette_harmony.load"
    bl_label = "Load PNG"
    bl_description = "Load a saved palette, or any PNG with vertical color stripes"
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".png"
    filter_glob: StringProperty(default="*.png", options={'HIDDEN'})

    def execute(self, context):
        pal = context.scene.palette_harmony
        path = bpy.path.abspath(self.filepath)
        try:
            colors = read_picture(path)
        except (OSError, RuntimeError, ValueError) as ex:
            self.report({'ERROR'}, f"Could not load: {ex}")
            return {'CANCELLED'}
        _loaded(self, pal, colors)
        pal.title = os.path.splitext(os.path.basename(path))[0]
        return {'FINISHED'}


class PALH_OT_copy(bpy.types.Operator):
    bl_idname = "palette_harmony.copy"
    bl_label = "Copy Link"
    bl_description = "Copy the palette as a Coolors link, to open or save it on the website"

    @classmethod
    def poll(cls, context):
        return len(context.scene.palette_harmony.colors) > 0

    def execute(self, context):
        code = _codes(_colors(context.scene.palette_harmony)).lower()
        context.window_manager.clipboard = "https://coolors.co/" + code
        self.report({'INFO'}, "Coolors link copied")
        return {'FINISHED'}


class PALH_OT_paste(bpy.types.Operator):
    bl_idname = "palette_harmony.paste"
    bl_label = "Paste"
    bl_description = "Replace the palette with a copied Coolors link or a list of hex codes"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        colors = harmony.parse_colors(context.window_manager.clipboard)
        if not colors:
            self.report({'ERROR'}, "No colors in the clipboard. Copy a Coolors palette link or hex codes first")
            return {'CANCELLED'}
        _loaded(self, context.scene.palette_harmony, colors)
        return {'FINISHED'}


# --------------------------------------------------------------------------- panels

class _Panel:
    bl_label = "Palette Harmony"
    bl_region_type = 'UI'
    bl_category = "Palette"

    def draw(self, context):
        pal = context.scene.palette_harmony
        layout = self.layout

        layout.prop(pal, "title")
        row = layout.row(align=True)
        row.operator("palette_harmony.save", icon='FILE_TICK')
        row.operator("palette_harmony.load", icon='FILE_FOLDER')
        row = layout.row(align=True)
        row.operator("palette_harmony.paste", icon='PASTEDOWN')
        row.operator("palette_harmony.copy", icon='COPYDOWN')

        col = layout.column(align=True)
        for i, item in enumerate(pal.colors):
            row = col.row(align=True)
            row.prop(item, "color", text="")
            row.prop(item, "hex", text="")
            row.prop(item, "lock", text="", icon='LOCKED' if item.lock else 'UNLOCKED')
            sub = row.row(align=True)
            sub.enabled = not item.lock
            sub.operator("palette_harmony.random", text="", icon='FILE_REFRESH').index = i
            row.operator("palette_harmony.move_up", text="", icon='TRIA_UP').index = i
            row.operator("palette_harmony.remove", text="", icon='X').index = i
        layout.operator("palette_harmony.add", icon='ADD')

        col = layout.column(align=True)
        col.scale_y = 1.4
        col.operator("palette_harmony.random", icon='SHADERFX')
        row = col.row(align=True)
        row.operator("palette_harmony.harmonize", icon='COLOR')
        row.operator("palette_harmony.auto", icon='CHECKMARK')

        options = _Options.current(pal)
        if options:
            box = layout.box()
            box.label(text="Click a name to use it:")
            now = _codes(_colors(pal))
            grid = box.grid_flow(row_major=True, columns=2, even_columns=True, even_rows=True)
            for name, codes, icon in options:
                cell = grid.column(align=True)
                cell.template_icon(icon_value=icon, scale=4.0)
                cell.operator("palette_harmony.use", text=name, depress=codes == now).codes = codes
            box.operator("palette_harmony.harmonize", text="More Options", icon='FILE_REFRESH').more = True


class PALH_PT_view3d(_Panel, bpy.types.Panel):
    bl_idname = "PALH_PT_view3d"
    bl_space_type = 'VIEW_3D'


class PALH_PT_image(_Panel, bpy.types.Panel):
    bl_idname = "PALH_PT_image"
    bl_space_type = 'IMAGE_EDITOR'


classes = (PALH_Color, PALH_Palette, PALH_OT_harmonize, PALH_OT_auto, PALH_OT_use, PALH_OT_random, PALH_OT_add,
           PALH_OT_remove, PALH_OT_move_up, PALH_OT_save, PALH_OT_load, PALH_OT_copy, PALH_OT_paste,
           PALH_PT_view3d, PALH_PT_image)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.palette_harmony = PointerProperty(type=PALH_Palette)
    _Options.icons = bpy.utils.previews.new()


def unregister():
    _Options.clear()
    bpy.utils.previews.remove(_Options.icons)
    _Options.icons = None
    del bpy.types.Scene.palette_harmony
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
