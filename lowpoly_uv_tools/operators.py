# SPDX-License-Identifier: GPL-3.0-or-later
import math

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty, IntProperty

from . import uv_core as core
from .uv_core import UVToolError

TEXTURE_SIZES = [(s, s, f"{s} x {s} px") for s in ("256", "512", "1024", "2048")]
FOLLOW_MODES = [
    ('LENGTH_AVERAGE', "Length Average", "Average edge lengths of each loop (best for most low-poly strips)"),
    ('LENGTH', "Length", "Use the real edge lengths"),
    ('EVEN', "Even", "Every quad becomes the same size"),
]
PACK_SHAPES = [
    ('AABB', "Box (fast)", "Pack islands by their bounding boxes: instant, ideal for low-poly"),
    ('CONCAVE', "Exact (slow)", "Pack by the islands' real outlines: tighter, but Blender can take "
                                "many seconds on L- or cross-shaped islands"),
]
REGION_ITEMS = [
    ('FULL', "Full (0-1)", "Whole UV square"),
    ('LEFT', "Left Half", ""),
    ('RIGHT', "Right Half", ""),
    ('TOP', "Top Half", ""),
    ('BOTTOM', "Bottom Half", ""),
    ('TOP_LEFT', "Top Left Quarter", ""),
    ('TOP_RIGHT', "Top Right Quarter", ""),
    ('BOTTOM_LEFT', "Bottom Left Quarter", ""),
    ('BOTTOM_RIGHT', "Bottom Right Quarter", ""),
    ('CUSTOM', "Custom", "Use the Min/Max values below"),
]


def _edit_mesh_poll(cls, context):
    obj = context.edit_object
    if obj is None or obj.type != 'MESH':
        cls.poll_message_set("Enter Edit Mode on a mesh object first")
        return False
    return True


def _get_edit_bmesh(context):
    obj = context.edit_object
    bm = bmesh.from_edit_mesh(obj.data)
    uv_layer = bm.loops.layers.uv.active
    if uv_layer is None:
        raise UVToolError(f"'{obj.name}' has no UV map; run Setup or add one in Object Data > UV Maps")
    return obj, bm, uv_layer


def _active_face(bm, sync):
    face = bm.faces.active
    if face is None or face.hide or not face.select:
        raise UVToolError("No active face: click a face in Face select mode to make it active")
    return face


class LPUV_OT_setup(bpy.types.Operator):
    """Create a material with a color-grid texture and assign it to the selected mesh objects"""
    bl_idname = "lowpoly_uv.setup"
    bl_label = "Setup Material & Grid"
    bl_options = {'REGISTER', 'UNDO'}

    size: EnumProperty(name="Texture Size", items=TEXTURE_SIZES, default="512")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            cls.poll_message_set("Select a mesh object (make it active)")
            return False
        return True

    def execute(self, context):
        active = context.active_object
        objects = [o for o in context.selected_objects if o.type == 'MESH']
        if active not in objects:
            objects.append(active)
        size = int(self.size)

        was_edit = context.mode == 'EDIT_MESH'
        if was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            kept = []  # names of images that were replaced but kept
            image = self._image(f"{active.name}_ColorGrid", size, kept)
            mat = self._material(f"{active.name}_UV", image, kept)
            replaced = []
            for obj in objects:
                if not obj.data.uv_layers:
                    obj.data.uv_layers.new(name="UVMap")
                mats = obj.data.materials
                if mat.name in [m.name for m in mats if m]:
                    continue
                if len(mats) == 0:
                    mats.append(mat)
                else:
                    if mats[0] is not None:
                        replaced.append(f"{obj.name}: {mats[0].name}")
                        mats[0].use_fake_user = True  # don't let Blender drop it on save
                    mats[0] = mat
        finally:
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')

        space = context.space_data
        if space is not None and space.type == 'IMAGE_EDITOR':
            space.image = image
        msg = f"'{mat.name}' with {size}px color grid on {len(objects)} object(s)"
        if replaced:
            msg += "; replaced slot 1 material on " + ", ".join(replaced)
        if kept:
            msg += "; your previous texture is kept in this file as " + ", ".join(f"'{n}'" for n in kept)
        self.report({'WARNING'} if kept else {'INFO'}, msg)
        return {'FINISHED'}

    @staticmethod
    def _is_plain_grid(img):
        """True for an untouched generated image: nothing is lost by regenerating it."""
        return img.source == 'GENERATED' and not img.is_dirty and img.packed_file is None

    @staticmethod
    def _keep(img, kept):
        """Make sure a replaced image survives, including paint that was never saved."""
        img.use_fake_user = True
        if img.is_dirty:
            img.pack()  # stores the painted pixels inside the .blend
        if img.name not in kept:
            kept.append(img.name)

    @classmethod
    def _image(cls, name, size, kept):
        img = bpy.data.images.get(name)
        if img is not None and cls._is_plain_grid(img):
            img.generated_width = size
            img.generated_height = size
            img.generated_type = 'COLOR_GRID'
            return img
        if img is not None:
            img.name = name + "_old"  # a painted/loaded image: keep it, never overwrite
            cls._keep(img, kept)
        img = bpy.data.images.new(name, size, size, alpha=False)
        img.generated_type = 'COLOR_GRID'
        return img

    @classmethod
    def _material(cls, name, image, kept):
        mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
        if hasattr(mat, "use_nodes") and not mat.use_nodes:
            mat.use_nodes = True
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
        if bsdf is None:
            bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
            out = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL'), None) \
                or nt.nodes.new("ShaderNodeOutputMaterial")
            nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
        tex = next((n for n in nt.nodes if n.type == 'TEX_IMAGE'), None)
        if tex is None:
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.location = (bsdf.location.x - 320, bsdf.location.y)
        if tex.image is not None and tex.image != image and not cls._is_plain_grid(tex.image):
            cls._keep(tex.image, kept)
        tex.image = image
        tex.interpolation = 'Closest'  # crisp pixels for low-poly texturing
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        nt.nodes.active = tex
        return mat


class LPUV_OT_straighten_follow(bpy.types.Operator):
    """Make the active quad a straight rectangle, then Follow Active Quads over its UV island"""
    bl_idname = "lowpoly_uv.straighten_follow"
    bl_label = "Straighten & Follow Quads"
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(name="Edge Length Mode", items=FOLLOW_MODES, default='LENGTH_AVERAGE')

    @classmethod
    def poll(cls, context):
        return _edit_mesh_poll(cls, context)

    def execute(self, context):
        sync = context.tool_settings.use_uv_select_sync
        try:
            obj, bm, uv = _get_edit_bmesh(context)
            active = _active_face(bm, sync)
            allowed = core.visible_faces(bm, sync)
            island = core.uv_island(active, uv, allowed)
            core.straighten_quad(active, uv)
            core.set_uv_selection(bm, island, sync)
            bm.faces.active = active
            bmesh.update_edit_mesh(obj.data)
            island_ids = {f.index for f in island}
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}

        non_quads = sum(1 for f in island if len(f.verts) != 4)
        if len(island) > 1:
            result = bpy.ops.uv.follow_active_quads(mode=self.mode)
            if 'FINISHED' not in result:
                self.report({'ERROR'}, "Follow Active Quads failed on this island")
                return {'CANCELLED'}
        msg = f"Straightened active quad; island of {len(island)} face(s)"
        warnings = []
        if non_quads:
            warnings.append(f"{non_quads} non-quad face(s) were not unfolded: seam them off first")
        if len(island) > 1:
            bm = bmesh.from_edit_mesh(obj.data)
            uv = bm.loops.layers.uv.active
            quads = [f for f in bm.faces if f.index in island_ids and len(f.verts) == 4]
            if core.self_overlap(quads, uv) > 0.01:
                warnings.append("the result overlaps itself: add a seam where the island branches, "
                                "then straighten each part")
        if warnings:
            self.report({'WARNING'}, msg + "; " + "; ".join(warnings))
        else:
            self.report({'INFO'}, msg)
        return {'FINISHED'}


class LPUV_OT_copy_matching(bpy.types.Operator):
    """Copy the UVs of the source group (the selected faces linked to the active face)
to every other selected face group with the same topology"""
    bl_idname = "lowpoly_uv.copy_matching"
    bl_label = "Copy UVs to Matching Groups"
    bl_options = {'REGISTER', 'UNDO'}

    mirror_x: BoolProperty(
        name="Mirror X",
        description="Targets are mirror images of the source across the object's local X axis "
                    "(left/right halves). Off: mirrored parts are detected automatically",
        default=False,
    )
    flip_u: BoolProperty(
        name="Flip U",
        description="Flip the copied UVs horizontally around the source island's centre",
        default=False,
    )

    @classmethod
    def poll(cls, context):
        return _edit_mesh_poll(cls, context)

    def execute(self, context):
        sync = context.tool_settings.use_uv_select_sync
        try:
            obj, bm, uv = _get_edit_bmesh(context)
            active = _active_face(bm, sync)
            selected = set(core.uv_selected_faces(bm, sync)) | {active}
            groups = core.mesh_components(selected)
            if len(groups) == 1:
                # One connected part (e.g. a head with a seam down the middle):
                # its UV islands are the groups instead.
                groups = core.uv_islands(selected, uv, selected)
            source = next(g for g in groups if active in g)
            targets = [g for g in groups if g is not source]
            if not targets:
                raise UVToolError(
                    "Only one face group selected: select the source group (with the active face) "
                    "and at least one separate target group (a separate part, or an island cut off by a seam)")
            src_loops = [l for f in source for l in f.loops]
            x0, _, x1, _ = core.uv_bounds(src_loops, uv)
            pivot = (x0 + x1) / 2
            ok, failed = 0, 0
            for tgt in targets:
                mapping = core.match_groups(source, tgt, active, self.mirror_x)
                if mapping is None:
                    failed += 1
                    continue
                core.copy_uvs(mapping, uv, self.flip_u, pivot)
                ok += 1
            if ok == 0:
                raise UVToolError(
                    f"None of the {failed} target group(s) match the source: they need the same "
                    "number of faces, vertices and the same connections")
            bmesh.update_edit_mesh(obj.data)
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        if failed:
            self.report({'WARNING'}, f"Copied to {ok} group(s); {failed} group(s) didn't match and were skipped")
        else:
            self.report({'INFO'}, f"Copied UVs to {ok} group(s)")
        return {'FINISHED'}


class LPUV_OT_pack_region(bpy.types.Operator):
    """Pack the selected UV islands into a region of the UV square"""
    bl_idname = "lowpoly_uv.pack_region"
    bl_label = "Pack into Region"
    bl_options = {'REGISTER', 'UNDO'}

    region: EnumProperty(name="Region", items=REGION_ITEMS, default='FULL')
    custom_min: FloatVectorProperty(name="Min", size=2, default=(0.0, 0.0), soft_min=0.0, soft_max=1.0)
    custom_max: FloatVectorProperty(name="Max", size=2, default=(1.0, 1.0), soft_min=0.0, soft_max=1.0)
    margin_px: IntProperty(name="Margin (px)", description="Minimum gap between islands and to the "
                           "region border, in texture pixels", default=4, min=0, max=128)
    size: EnumProperty(name="Texture Size", items=TEXTURE_SIZES, default="512",
                       description="Used to convert the pixel margin to UV units")
    rotate: BoolProperty(name="Rotate", description="Allow 90° rotations (square regions only)", default=True)
    keep_overlaps: BoolProperty(name="Keep Overlaps", description="Islands stacked on top of each other "
                                "(e.g. by Copy to Matching) are packed as one and stay stacked", default=True)
    shape: EnumProperty(name="Shape", items=PACK_SHAPES, default='AABB')

    @classmethod
    def poll(cls, context):
        return _edit_mesh_poll(cls, context)

    def _region(self):
        if self.region == 'CUSTOM':
            x0, y0 = self.custom_min
            x1, y1 = self.custom_max
        else:
            x0, y0, x1, y1 = core.PACK_REGIONS[self.region]
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            raise UVToolError("Custom region is empty: Max must be greater than Min on both axes")
        m = self.margin_px / int(self.size)
        x0, y0, x1, y1 = x0 + m, y0 + m, x1 - m, y1 - m
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            raise UVToolError("Margin is too large for this region")
        return x0, y0, x1, y1, m

    def execute(self, context):
        sync = context.tool_settings.use_uv_select_sync
        try:
            obj, bm, uv = _get_edit_bmesh(context)
            x0, y0, x1, y1, m = self._region()
            w, h = x1 - x0, y1 - y0
            selected = core.uv_selected_faces(bm, sync)
            if not selected:
                raise UVToolError("No UV islands selected")
            allowed = core.visible_faces(bm, sync)
            islands = core.uv_islands(selected, uv, allowed)
            faces = set().union(*islands)
            # Stacked copies: only the first island of each stack is packed; the others
            # then get the same move, so they stay on top of it.
            stacks = core.stacked_groups(islands, uv) if self.keep_overlaps else [[i] for i in islands]
            leaders = set().union(*(s[0] for s in stacks))
            core.set_uv_selection(bm, leaders, sync)
            loops = [l for f in faces for l in f.loops]

            # Pre-stretch so packing into the unit square == packing into a w x h region.
            core.transform_uvs(loops, uv, (1 / w, 1 / h), (0, 0))
            bx0, by0, bx1, by1 = core.uv_bounds(loops, uv)
            tx, ty = math.floor((bx0 + bx1) / 2), math.floor((by0 + by1) / 2)
            core.transform_uvs(loops, uv, (1, 1), (-tx, -ty))
            followers = []  # (reference corners of the leader, their UVs now, follower face ids)
            for stack in stacks:
                if len(stack) > 1:
                    ref = core.reference_corners(stack[0], uv)
                    if ref is None:
                        continue
                    bm.faces.ensure_lookup_table()
                    before = [bm.faces[fi].loops[k][uv].uv.copy() for fi, k in ref]
                    followers.append((ref, before, [f.index for isl in stack[1:] for f in isl]))
            bmesh.update_edit_mesh(obj.data)
            face_ids = [f.index for f in faces]
        except UVToolError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}

        square = abs(w - h) < 1e-6
        result = bpy.ops.uv.pack_islands(
            udim_source='CLOSEST_UDIM',
            rotate=self.rotate and square,
            rotate_method='CARDINAL',
            scale=True,
            # ADD is a fixed gap in packed space; FRACTION searches for the scale
            # iteratively and, with CONCAVE shapes, can take many seconds.
            margin_method='ADD',
            margin=min(m / min(w, h), 0.4),
            shape_method=self.shape,
        )
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        uv = bm.loops.layers.uv.active
        loops = [l for i in face_ids for l in bm.faces[i].loops]
        if 'FINISHED' not in result:
            self.report({'ERROR'}, "Blender's Pack Islands failed")
            return {'CANCELLED'}
        for ref, before, follower_ids in followers:
            after = [bm.faces[fi].loops[k][uv].uv.copy() for fi, k in ref]
            move = core.affine_from(before, after)
            for fi in follower_ids:
                for l in bm.faces[fi].loops:
                    l[uv].uv = move(l[uv].uv)
        bx0, by0, bx1, by1 = core.uv_bounds(loops, uv)
        tx, ty = math.floor((bx0 + bx1) / 2), math.floor((by0 + by1) / 2)
        core.transform_uvs(loops, uv, (w, h), (x0 - tx * w, y0 - ty * h))
        core.set_uv_selection(bm, {bm.faces[i] for i in face_ids}, sync)
        bmesh.update_edit_mesh(obj.data)

        msg = f"Packed {len(faces)} face(s) into {self.region.replace('_', ' ').title()}"
        if self.rotate and not square:
            msg += " (rotation off: region isn't square)"
        self.report({'INFO'}, msg)
        return {'FINISHED'}


classes = (
    LPUV_OT_setup,
    LPUV_OT_straighten_follow,
    LPUV_OT_copy_matching,
    LPUV_OT_pack_region,
)
