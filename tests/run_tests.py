"""Background-mode tests for Low Poly UV Tools.

Run:  blender -b --factory-startup --python tests/run_tests.py
Exits with code 1 if any test fails.
"""
import math
import os
import sys
import traceback

import bmesh
import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import lowpoly_uv_tools  # noqa: E402
from lowpoly_uv_tools import uv_core  # noqa: E402

lowpoly_uv_tools.register()

RESULTS = []


def test(fn):
    RESULTS.append(fn)
    return fn


# --------------------------------------------------------------------------- helpers

def reset():
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.images):
        for d in list(coll):
            coll.remove(d)
    bpy.context.scene.tool_settings.use_uv_select_sync = False


def edit(obj):
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    if obj.mode != 'EDIT':
        bpy.ops.object.mode_set(mode='EDIT')
    bm = bmesh.from_edit_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    return bm, bm.loops.layers.uv.active


def select(obj, bm, faces, active=None):
    sync = bpy.context.scene.tool_settings.use_uv_select_sync
    uv_core.set_uv_selection(bm, faces, sync)
    if active is not None:
        bm.faces.active = active
    bmesh.update_edit_mesh(obj.data)


def expect_error(op_call, contains):
    try:
        op_call()
    except RuntimeError as ex:
        assert contains.lower() in str(ex).lower(), f"wrong error: {ex}"
        return str(ex)
    raise AssertionError(f"expected error containing {contains!r}")


def is_axis_rect(face, uv, tol=1e-4):
    pts = [l[uv].uv for l in face.loops]
    for i in range(len(pts)):
        d = pts[(i + 1) % len(pts)] - pts[i]
        if abs(d.x) > tol and abs(d.y) > tol:
            return False
    return True


def grid_object(x=5, y=4):
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=x, y_subdivisions=y, size=2)
    obj = bpy.context.object
    bm, uv = edit(obj)
    # Messy UVs: rotate 23 degrees and shear, as a quick unwrap might leave them.
    for f in bm.faces:
        for l in f.loops:
            p = l[uv].uv
            c, s = math.cos(0.4), math.sin(0.4)
            l[uv].uv = Vector((c * p.x - s * p.y + 0.15 * p.y, s * p.x + c * p.y))
    bmesh.update_edit_mesh(obj.data)
    return obj


# --------------------------------------------------------------------------- 1. setup

@test
def setup_object_mode():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    assert bpy.ops.lowpoly_uv.setup() == {'FINISHED'}
    mat = obj.data.materials[0]
    assert mat.name == "Cube_UV"
    tex = next(n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE')
    img = tex.image
    assert tuple(img.size) == (512, 512), img.size
    assert img.generated_type == 'COLOR_GRID'
    bsdf = next(n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    assert bsdf.inputs["Base Color"].links[0].from_node == tex
    # idempotent: no duplicates on re-run
    assert bpy.ops.lowpoly_uv.setup() == {'FINISHED'}
    assert len(bpy.data.materials) == 1 and len(bpy.data.images) == 1
    assert len(obj.data.materials) == 1


@test
def setup_edit_mode_multi_object_and_size():
    reset()
    bpy.ops.mesh.primitive_cube_add(location=(3, 0, 0))
    a = bpy.context.object
    bpy.ops.mesh.primitive_uv_sphere_add()
    b = bpy.context.object
    while b.data.uv_layers:
        b.data.uv_layers.remove(b.data.uv_layers[0])
    a.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    assert bpy.ops.lowpoly_uv.setup(size='1024') == {'FINISHED'}
    assert bpy.context.object.mode == 'EDIT', "should return to edit mode"
    assert a.data.materials[0] == b.data.materials[0]
    assert len(b.data.uv_layers) == 1, "missing UV map should be created"
    assert tuple(bpy.data.images[0].size) == (1024, 1024)


@test
def setup_poll_message():
    reset()
    bpy.ops.object.empty_add()
    assert not bpy.ops.lowpoly_uv.setup.poll()


@test
def setup_replaces_existing_material():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    obj.data.materials.append(bpy.data.materials.new("Old"))
    bpy.ops.lowpoly_uv.setup()
    assert obj.data.materials[0].name == "Cube_UV" and len(obj.data.materials) == 1


# --------------------------------------------------------------------------- 2. straighten

def _run_straighten(sync):
    reset()
    bpy.context.scene.tool_settings.use_uv_select_sync = sync
    obj = grid_object()
    bm, uv = edit(obj)
    active = bm.faces[7]
    select(obj, bm, [active], active)
    assert bpy.ops.lowpoly_uv.straighten_follow() == {'FINISHED'}
    bm, uv = edit(obj)
    bad = [f.index for f in bm.faces if not is_axis_rect(f, uv)]
    assert not bad, f"faces not straightened: {bad}"
    # island stays connected (shared UVs at shared verts)
    island = uv_core.uv_island(bm.faces[0], uv, bm.faces)
    assert len(island) == len(bm.faces), f"island split: {len(island)}/{len(bm.faces)}"


@test
def straighten_follow_sync_off():
    _run_straighten(False)


@test
def straighten_follow_sync_on():
    _run_straighten(True)


@test
def straighten_only_touches_island():
    reset()
    obj = grid_object()
    bm, uv = edit(obj)
    # Split the island: move face 0 away (as if a seam cut it off)
    for l in bm.faces[0].loops:
        l[uv].uv += Vector((5, 5))
    before = [l[uv].uv.copy() for l in bm.faces[0].loops]
    select(obj, bm, bm.faces, bm.faces[7])
    bpy.ops.lowpoly_uv.straighten_follow()
    bm, uv = edit(obj)
    after = [l[uv].uv.copy() for l in bm.faces[0].loops]
    assert all((a - b).length < 1e-6 for a, b in zip(before, after)), "other island moved"


@test
def straighten_errors():
    reset()
    bpy.ops.mesh.primitive_cone_add(vertices=6)
    obj = bpy.context.object
    bm, uv = edit(obj)
    tri = next(f for f in bm.faces if len(f.verts) == 3)
    select(obj, bm, [tri], tri)
    print("  ->", expect_error(bpy.ops.lowpoly_uv.straighten_follow, "must be a quad"))
    bm, uv = edit(obj)
    bm.faces.active = None
    bmesh.update_edit_mesh(obj.data)
    print("  ->", expect_error(bpy.ops.lowpoly_uv.straighten_follow, "no active face"))
    bpy.ops.object.mode_set(mode='OBJECT')
    while obj.data.uv_layers:
        obj.data.uv_layers.remove(obj.data.uv_layers[0])
    bm, uv = edit(obj)
    bm.faces.active = bm.faces[0]
    bmesh.update_edit_mesh(obj.data)
    print("  ->", expect_error(bpy.ops.lowpoly_uv.straighten_follow, "no UV map"))
    bpy.ops.object.mode_set(mode='OBJECT')
    assert not bpy.ops.lowpoly_uv.straighten_follow.poll(), "needs edit mode"


@test
def straighten_collapsed_uvs():
    reset()
    bpy.ops.mesh.primitive_plane_add()
    obj = bpy.context.object
    bm, uv = edit(obj)
    for l in bm.faces[0].loops:
        l[uv].uv = Vector((0.5, 0.5))
    select(obj, bm, [bm.faces[0]], bm.faces[0])
    print("  ->", expect_error(bpy.ops.lowpoly_uv.straighten_follow, "unwrap"))


# --------------------------------------------------------------------------- 3. copy

def two_part_object(mirror):
    """One mesh with a source part and a copy (translated, or mirrored on X)."""
    bpy.ops.mesh.primitive_cylinder_add(vertices=6)
    obj = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.transform.translate(value=(2, 0, 0))
    bpy.ops.mesh.duplicate()
    if mirror:
        bpy.ops.transform.mirror(orient_type='GLOBAL', constraint_axis=(True, False, False),
                                 center_override=(0, 0, 0))
        bpy.ops.mesh.flip_normals()
    else:
        bpy.ops.transform.translate(value=(0, 4, 0))
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.smart_project(island_margin=0.02)
    bm, uv = edit(obj)
    comps = uv_core.mesh_components(bm.faces)
    src = next(c for c in comps if all(v.co.x > 0 and v.co.y < 2 for f in c for v in f.verts))
    tgt = next(c for c in comps if c is not src)
    # Give the source a distinctive layout, and scramble the target.
    for f in src:
        for l in f.loops:
            l[uv].uv = Vector((l.vert.co.y * 0.1 + l.vert.co.z * 0.05 + 0.3, l.vert.co.z * 0.2 + f.index * 0.01))
    for f in tgt:
        for l in f.loops:
            l[uv].uv = Vector((0.9, 0.9))
    return obj, bm, uv, src, tgt


def _check_copied(obj, mirror, flip_u=False):
    bm, uv = edit(obj)
    comps = uv_core.mesh_components(bm.faces)
    src = next(c for c in comps if all(v.co.x > 0 and v.co.y < 2 for f in c for v in f.verts))
    tgt = next(c for c in comps if c is not src)
    src_uv = {}
    for f in src:
        key_f = frozenset((round(v.co.x, 4), round(v.co.y, 4), round(v.co.z, 4)) for v in f.verts)
        for l in f.loops:
            src_uv[(key_f, (round(l.vert.co.x, 4), round(l.vert.co.y, 4), round(l.vert.co.z, 4)))] = l[uv].uv.copy()
    xs = [u.x for u in src_uv.values()]
    pivot = (min(xs) + max(xs)) / 2

    def key(co):
        x = -co.x if mirror else co.x
        y = co.y - (0 if mirror else 4)
        return (round(x, 4), round(y, 4), round(co.z, 4))

    for f in tgt:
        key_f = frozenset(key(v.co) for v in f.verts)
        for l in f.loops:
            expected = src_uv[(key_f, key(l.vert.co))]
            if flip_u:
                expected = Vector((2 * pivot - expected.x, expected.y))
            assert (l[uv].uv - expected).length < 1e-5, f"face {f.index}: {l[uv].uv} != {expected}"


@test
def copy_translated_copy():
    reset()
    obj, bm, uv, src, tgt = two_part_object(mirror=False)
    active = next(iter(src))
    select(obj, bm, list(src) + list(tgt), active)
    assert bpy.ops.lowpoly_uv.copy_matching() == {'FINISHED'}
    _check_copied(obj, mirror=False)


@test
def copy_mirrored_copy():
    reset()
    obj, bm, uv, src, tgt = two_part_object(mirror=True)
    active = next(iter(src))
    select(obj, bm, list(src) + list(tgt), active)
    assert bpy.ops.lowpoly_uv.copy_matching(mirror_x=True) == {'FINISHED'}
    _check_copied(obj, mirror=True)


@test
def copy_mirrored_flip_u_sync_on():
    reset()
    bpy.context.scene.tool_settings.use_uv_select_sync = True
    obj, bm, uv, src, tgt = two_part_object(mirror=True)
    select(obj, bm, list(src) + list(tgt), next(iter(src)))
    assert bpy.ops.lowpoly_uv.copy_matching(mirror_x=True, flip_u=True) == {'FINISHED'}
    _check_copied(obj, mirror=True, flip_u=True)


@test
def copy_errors():
    reset()
    obj, bm, uv, src, tgt = two_part_object(mirror=False)
    select(obj, bm, list(src), next(iter(src)))
    print("  ->", expect_error(bpy.ops.lowpoly_uv.copy_matching, "only one face group"))
    # Different topology: delete one target face
    bm, uv = edit(obj)
    comps = uv_core.mesh_components(bm.faces)
    src = next(c for c in comps if all(v.co.y < 2 for f in c for v in f.verts))
    tgt = next(c for c in comps if c is not src)
    bmesh.ops.delete(bm, geom=[next(iter(tgt))], context='FACES_ONLY')
    bm.faces.ensure_lookup_table()
    comps = uv_core.mesh_components(bm.faces)
    src = next(c for c in comps if all(v.co.y < 2 for f in c for v in f.verts))
    select(obj, bm, list(bm.faces), next(iter(src)))
    print("  ->", expect_error(bpy.ops.lowpoly_uv.copy_matching, "match the source"))


@test
def copy_non_manifold_parts():
    """Regression (LowPolyChar19 'thighs'): parts with an edge shared by 3 faces must still match."""
    reset()
    me = bpy.data.meshes.new("nm")
    bm = bmesh.new()
    for ox, sx in ((1.0, 1), (-1.0, -1)):  # source on +X, mirrored copy on -X
        v = [bm.verts.new((ox + sx * x, y, z)) for x, y, z in
             [(0, 0, 0), (0.5, 0, 0), (1, 0, 0), (0, 1, 0), (0.5, 1, 0), (1, 1, 0), (0.5, 0, 1), (0.5, 1, 1)]]
        faces = [(0, 1, 4, 3), (1, 2, 5, 4), (1, 4, 7, 6)]  # fin on the middle edge 1-4: non-manifold
        for idx in faces:
            bm.faces.new([v[i] for i in (idx if sx > 0 else reversed(idx))])
    uv = bm.loops.layers.uv.new("UVMap")
    for f in bm.faces:
        for l in f.loops:
            l[uv].uv = (l.vert.co.y * 0.3 + l.vert.co.z * 0.2 + 0.1, abs(l.vert.co.x) * 0.4) if l.vert.co.x > 0 else (0.9, 0.9)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new("nm", me)
    bpy.context.collection.objects.link(obj)
    bm, uv = edit(obj)
    src = [f for f in bm.faces if f.calc_center_median().x > 0]
    assert any(len(e.link_faces) == 3 for e in bm.edges), "test mesh should be non-manifold"
    select(obj, bm, list(bm.faces), src[0])
    assert bpy.ops.lowpoly_uv.copy_matching(mirror_x=True) == {'FINISHED'}
    bm, uv = edit(obj)
    by_pos = {}
    for f in bm.faces:
        for l in f.loops:
            co = l.vert.co
            if co.x > 0:
                by_pos[(round(co.x, 4), round(co.y, 4), round(co.z, 4))] = l[uv].uv.copy()
    for f in bm.faces:
        if f.calc_center_median().x < 0:
            for l in f.loops:
                co = l.vert.co
                exp = by_pos[(round(-co.x, 4), round(co.y, 4), round(co.z, 4))]
                assert (l[uv].uv - exp).length < 1e-5, f"{tuple(co)}: {tuple(l[uv].uv)} != {tuple(exp)}"


# --------------------------------------------------------------------------- 4. pack

def pack_object():
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.smart_project(island_margin=0.0)
    return obj


def _check_pack(region, margin_px, size, rotate=True, custom=None, sync=False):
    reset()
    bpy.context.scene.tool_settings.use_uv_select_sync = sync
    obj = pack_object()
    bm, uv = edit(obj)
    islands = uv_core.uv_islands(bm.faces, uv, bm.faces)
    assert len(islands) == 6, len(islands)
    chosen = set().union(*islands[:4])
    rest = [f for f in bm.faces if f not in chosen]
    before_rest = [l[uv].uv.copy() for f in rest for l in f.loops]
    # Select only ONE face of each chosen island: the operator must grow to whole islands.
    select(obj, bm, [next(iter(i)) for i in islands[:4]])
    kw = dict(region=region, margin_px=margin_px, size=str(size), rotate=rotate)
    if custom:
        kw.update(custom_min=custom[:2], custom_max=custom[2:])
    assert bpy.ops.lowpoly_uv.pack_region(**kw) == {'FINISHED'}
    bm, uv = edit(obj)
    x0, y0, x1, y1 = custom if custom else uv_core.PACK_REGIONS[region]
    m = margin_px / size
    bx0, by0, bx1, by1 = uv_core.uv_bounds([l for f in chosen for l in f.loops], uv)
    eps = 1e-5
    assert bx0 >= x0 + m - eps and by0 >= y0 + m - eps, (bx0, by0)
    assert bx1 <= x1 - m + eps and by1 <= y1 - m + eps, (bx1, by1)
    used = (bx1 - bx0) * (by1 - by0) / ((x1 - x0) * (y1 - y0))
    assert used > 0.3, f"packing uses only {used:.0%} of the region"
    after_rest = [l[uv].uv.copy() for f in rest for l in f.loops]
    assert all((a - b).length < 1e-6 for a, b in zip(before_rest, after_rest)), "unselected islands moved"
    # shapes not distorted: each island's face aspect preserved (cube faces are squares)
    for isl in uv_core.uv_islands(chosen, uv, chosen):
        a, b, c, d = uv_core.uv_bounds([l for f in isl for l in f.loops], uv)
        assert abs((c - a) - (d - b)) < 1e-4, f"island distorted: {(c - a):.4f} x {(d - b):.4f}"
    # islands don't overlap and keep the margin between them
    boxes = [uv_core.uv_bounds([l for f in isl for l in f.loops], uv)
             for isl in uv_core.uv_islands(chosen, uv, chosen)]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            gap = max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])
            assert gap >= m * 0.95 - eps, f"islands {i},{j} gap {gap:.5f} < margin {m:.5f}"
    print(f"  -> {region}: bounds ({bx0:.3f},{by0:.3f})-({bx1:.3f},{by1:.3f}), fill {used:.0%}")


@test
def pack_full():
    _check_pack('FULL', 4, 512)


@test
def pack_left_half_sync_on():
    _check_pack('LEFT', 4, 512, sync=True)


@test
def pack_top_right_quarter():
    _check_pack('TOP_RIGHT', 8, 512)


@test
def pack_custom():
    _check_pack('CUSTOM', 2, 256, custom=(0.1, 0.6, 0.9, 0.95))


@test
def pack_zero_margin():
    _check_pack('BOTTOM', 0, 512)


@test
def pack_cross_island_is_fast():
    """Regression: the default cube's cross-shaped island froze the UI for 18 s+ with CONCAVE packing."""
    import time
    reset()
    bpy.ops.mesh.primitive_cube_add()  # default UVs: one cross-shaped (concave) island
    obj = bpy.context.object
    bm, uv = edit(obj)
    # Split one face off, stacked on another (what Copy UVs produces), as in the GUI session.
    for l in bm.faces[4].loops:
        l[uv].uv += Vector((0.0, 0.5))
    select(obj, bm, list(bm.faces))
    t = time.perf_counter()
    assert bpy.ops.lowpoly_uv.pack_region(region='TOP_RIGHT') == {'FINISHED'}
    secs = time.perf_counter() - t
    print(f"  -> default (box) pack took {secs:.3f}s")
    assert secs < 0.5, f"pack took {secs:.2f}s"
    bm, uv = edit(obj)
    bx0, by0, bx1, by1 = uv_core.uv_bounds([l for f in bm.faces for l in f.loops], uv)
    m = 4 / 512
    assert bx0 >= 0.5 + m - 1e-5 and by0 >= 0.5 + m - 1e-5 and bx1 <= 1 - m + 1e-5 and by1 <= 1 - m + 1e-5


@test
def pack_exact_shape_option():
    _check_pack_shape = lambda: bpy.ops.lowpoly_uv.pack_region(region='FULL', shape='CONCAVE')  # noqa: E731
    reset()
    obj = pack_object()
    bm, uv = edit(obj)
    select(obj, bm, list(bm.faces))
    assert _check_pack_shape() == {'FINISHED'}
    bm, uv = edit(obj)
    bx0, by0, bx1, by1 = uv_core.uv_bounds([l for f in bm.faces for l in f.loops], uv)
    assert 0 <= bx0 and bx1 <= 1 and 0 <= by0 and by1 <= 1


@test
def pack_errors():
    reset()
    obj = pack_object()
    bm, uv = edit(obj)
    select(obj, bm, [])
    print("  ->", expect_error(bpy.ops.lowpoly_uv.pack_region, "no uv islands selected"))
    select(obj, bm, list(bm.faces))
    print("  ->", expect_error(lambda: bpy.ops.lowpoly_uv.pack_region(region='CUSTOM', custom_min=(0.5, 0.5),
                                                                        custom_max=(0.4, 1)), "region is empty"))
    print("  ->", expect_error(lambda: bpy.ops.lowpoly_uv.pack_region(region='BOTTOM_LEFT', margin_px=128,
                                                                        size='256'), "margin is too large"))


# --------------------------------------------------------------------------- undo

@test
def undo_flags():
    for op in ("setup", "straighten_follow", "copy_matching", "pack_region"):
        cls = getattr(bpy.types, "LOWPOLY_UV_OT_" + op, None) or next(
            c for c in lowpoly_uv_tools.operators.classes if c.bl_idname == "lowpoly_uv." + op)
        assert {'REGISTER', 'UNDO'} <= set(cls.bl_options), op


def _undo_roundtrip(run, snapshot):
    """Mimic the UI: an undo step before and after the operator, then Ctrl+Z."""
    bpy.ops.ed.undo_push(message="before")
    before = snapshot()
    run()
    bpy.ops.ed.undo_push(message="after")
    assert snapshot() != before, "operator changed nothing"
    bpy.ops.ed.undo()
    after = snapshot()
    assert after == before, f"undo didn't restore state:\n{before}\n{after}"


def _uv_snapshot(obj):
    name = obj.name

    def snap():
        bm, uv = edit(bpy.data.objects[name])
        return [tuple(round(c, 5) for c in l[uv].uv) for f in bm.faces for l in f.loops]
    return snap


@test
def undo_straighten():
    reset()
    obj = grid_object()
    bm, uv = edit(obj)
    select(obj, bm, bm.faces, bm.faces[7])
    _undo_roundtrip(bpy.ops.lowpoly_uv.straighten_follow, _uv_snapshot(obj))


@test
def undo_pack():
    reset()
    obj = pack_object()
    bm, uv = edit(obj)
    select(obj, bm, bm.faces)
    _undo_roundtrip(lambda: bpy.ops.lowpoly_uv.pack_region(region='LEFT'), _uv_snapshot(obj))


@test
def undo_copy():
    reset()
    obj, bm, uv, src, tgt = two_part_object(mirror=False)
    select(obj, bm, list(src) + list(tgt), next(iter(src)))
    bmesh.update_edit_mesh(obj.data)
    _undo_roundtrip(bpy.ops.lowpoly_uv.copy_matching, _uv_snapshot(obj))


@test
def undo_setup_object_mode():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    snap = lambda: ([m.name for m in bpy.data.objects["Cube"].data.materials],  # noqa: E731
                    sorted(bpy.data.materials.keys()))
    _undo_roundtrip(bpy.ops.lowpoly_uv.setup, snap)


@test
def undo_setup_edit_mode():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    bpy.ops.object.mode_set(mode='EDIT')
    snap = lambda: ([m.name for m in bpy.data.objects["Cube"].data.materials],  # noqa: E731
                    sorted(bpy.data.materials.keys()))
    _undo_roundtrip(bpy.ops.lowpoly_uv.setup, snap)


# --------------------------------------------------------------------------- panel

@test
def panel_registered():
    assert hasattr(bpy.types, "LPUV_PT_panel")
    p = bpy.types.LPUV_PT_panel
    assert p.bl_space_type == 'IMAGE_EDITOR' and p.bl_region_type == 'UI'
    assert bpy.context.scene.lowpoly_uv.texture_size == '512'


@test
def unregister_reregister():
    lowpoly_uv_tools.unregister()
    assert not hasattr(bpy.types.Scene, "lowpoly_uv")
    lowpoly_uv_tools.register()


# --------------------------------------------------------------------------- run

failed = 0
for fn in RESULTS:
    try:
        fn()
        print(f"PASS {fn.__name__}")
    except Exception:
        failed += 1
        print(f"FAIL {fn.__name__}")
        traceback.print_exc()
print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} passed")
sys.stdout.flush()
os._exit(1 if failed else 0)
