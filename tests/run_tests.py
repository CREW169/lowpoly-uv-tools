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
from lowpoly_uv_tools import atlas, atlas_ops, overlay, picture, picture_ops, uv_core  # noqa: E402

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
def straighten_overlap_check():
    """self_overlap: ~0 for a straightened grid, > 1% around a 5-quad pole (Straighten then warns)."""
    reset()
    obj = grid_object()
    bm, uv = edit(obj)
    select(obj, bm, bm.faces, bm.faces[4])
    bpy.ops.lowpoly_uv.straighten_follow()
    bm, uv = edit(obj)
    assert uv_core.self_overlap(bm.faces, uv) < 0.001
    bpy.ops.object.mode_set(mode='OBJECT')
    reset()
    me = bpy.data.meshes.new("star")
    bm = bmesh.new()
    c = bm.verts.new((0, 0, 0))
    n = 5
    rim = [bm.verts.new((math.cos(a), math.sin(a), 0))
           for a in (2 * math.pi * k / (2 * n) for k in range(2 * n))]
    for k in range(n):
        bm.faces.new([c, rim[2 * k], rim[2 * k + 1], rim[(2 * k + 2) % (2 * n)]])
    uv = bm.loops.layers.uv.new("UVMap")
    for f in bm.faces:
        for l in f.loops:
            l[uv].uv = (0.5 + l.vert.co.x * 0.4, 0.5 + l.vert.co.y * 0.4)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new("star", me)
    bpy.context.collection.objects.link(obj)
    bm, uv = edit(obj)
    assert uv_core.self_overlap(bm.faces, uv) < 0.001, "flat star should not overlap before"
    select(obj, bm, bm.faces, bm.faces[0])
    assert bpy.ops.lowpoly_uv.straighten_follow() == {'FINISHED'}
    bm, uv = edit(obj)
    ov = uv_core.self_overlap(bm.faces, uv)
    assert ov > 0.01, f"5 quads around one vertex can't lie flat as a grid; overlap {ov:.3f}"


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
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=3, y_subdivisions=3)  # one part, one UV island
    grid = bpy.context.object
    bm, uv = edit(grid)
    select(grid, bm, list(bm.faces), bm.faces[0])
    print("  ->", expect_error(bpy.ops.lowpoly_uv.copy_matching, "only one face group"))
    bpy.ops.object.mode_set(mode='OBJECT')
    bpy.data.objects.remove(grid)
    obj, bm, uv, src, tgt = two_part_object(mirror=False)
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


@test
def copy_seam_split_halves():
    """One connected mesh cut by a seam at X=0: its two UV islands are the groups."""
    reset()
    me = bpy.data.meshes.new("halves")
    bm = bmesh.new()
    xs = [-2, -1, 0, 1, 2]
    grid = {(x, y): bm.verts.new((x, y, 0.3 * abs(x))) for x in xs for y in (0, 1, 2)}
    for i in range(4):
        for y in (0, 1):
            bm.faces.new([grid[xs[i], y], grid[xs[i + 1], y], grid[xs[i + 1], y + 1], grid[xs[i], y + 1]])
    uv = bm.loops.layers.uv.new("UVMap")
    for f in bm.faces:
        right = f.calc_center_median().x > 0
        for l in f.loops:
            co = l.vert.co
            # right half: a real layout; left half: its own (wrong) island elsewhere
            l[uv].uv = (0.1 + co.x * 0.2, 0.1 + co.y * 0.2) if right else (0.9 - abs(co.x) * 0.05, 0.6 + co.y * 0.1)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new("halves", me)
    bpy.context.collection.objects.link(obj)
    bm, uv = edit(obj)
    src = [f for f in bm.faces if f.calc_center_median().x > 0]
    select(obj, bm, list(bm.faces), src[0])
    assert bpy.ops.lowpoly_uv.copy_matching() == {'FINISHED'}, "mirror should be detected"
    bm, uv = edit(obj)
    right = {}
    for f in bm.faces:
        if f.calc_center_median().x > 0:
            for l in f.loops:
                right[(round(l.vert.co.x, 4), round(l.vert.co.y, 4))] = l[uv].uv.copy()
    for f in bm.faces:
        if f.calc_center_median().x < 0:
            for l in f.loops:
                exp = right[(round(-l.vert.co.x, 4), round(l.vert.co.y, 4))]
                assert (l[uv].uv - exp).length < 1e-5, f"{tuple(l.vert.co)}: {tuple(l[uv].uv)} != {tuple(exp)}"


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
    # Use the islands from before: without a margin two of them can end up edge to edge, and
    # searching again would then take the pair for one island.
    for isl in islands[:4]:
        a, b, c, d = uv_core.uv_bounds([l for f in isl for l in f.loops], uv)
        assert abs((c - a) - (d - b)) < 1e-4, f"island distorted: {(c - a):.4f} x {(d - b):.4f}"
    # islands don't overlap and keep the margin between them
    boxes = [uv_core.uv_bounds([l for f in isl for l in f.loops], uv)
             for isl in islands[:4]]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            gap = max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])
            assert gap >= m * 0.95 - eps, f"islands {i},{j} gap {gap:.5f} < margin {m:.5f}"
    print(f"  -> {region}: bounds ({bx0:.3f},{by0:.3f})-({bx1:.3f},{by1:.3f}), fill {used:.0%}")


@test
def pack_keeps_copied_overlaps():
    """Copy then Pack: the stacked copies must stay stacked (and can be split with keep_overlaps off)."""
    reset()
    obj, bm, uv, src, tgt = two_part_object(mirror=True)
    select(obj, bm, list(src) + list(tgt), next(iter(src)))
    assert bpy.ops.lowpoly_uv.copy_matching() == {'FINISHED'}
    bm, uv = edit(obj)

    def offsets():
        bm, uv = edit(obj)
        comps = uv_core.mesh_components(bm.faces)
        a, b = [uv_core.uv_bounds([l for f in c for l in f.loops], uv) for c in comps]
        return max(abs(x - y) for x, y in zip(a, b))

    assert offsets() < 1e-5
    select(obj, bm, list(bm.faces))
    assert bpy.ops.lowpoly_uv.pack_region(region='FULL') == {'FINISHED'}
    assert offsets() < 1e-5, "copied halves were pulled apart"
    bm, uv = edit(obj)
    select(obj, bm, list(bm.faces))
    assert bpy.ops.lowpoly_uv.pack_region(region='FULL', keep_overlaps=False) == {'FINISHED'}
    assert offsets() > 0.01, "keep_overlaps=False should separate them"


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
    for _ in range(20):  # the arrangement varies from run to run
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


def _paint(img):
    """Cover an image in one odd colour, like a brush would: unsaved changes in memory."""
    img.pixels.foreach_set([0.25, 0.5, 0.75, 1.0] * (img.size[0] * img.size[1]))
    img.update()
    assert img.is_dirty


def _painted_images():
    return [i for i in bpy.data.images if i.size[0] and
            all(abs(a - b) < 0.01 for a, b in zip(i.pixels[:3], (0.25, 0.5, 0.75)))]


@test
def setup_keeps_unsaved_paint():
    import tempfile
    reset()
    bpy.ops.mesh.primitive_cube_add()
    tex = lambda: next(n for n in bpy.data.materials["Cube_UV"].node_tree.nodes  # noqa: E731
                       if n.type == 'TEX_IMAGE')
    bpy.ops.lowpoly_uv.setup()
    _paint(tex().image)
    bpy.ops.lowpoly_uv.setup(size="1024")  # twice, with paint each time
    assert len(_painted_images()) == 1, "paint on the grid was erased"
    assert tuple(tex().image.size) == (1024, 1024) and tex().image not in _painted_images()
    _paint(tex().image)
    bpy.ops.lowpoly_uv.setup()
    # an image of the user's own, put in the same texture node
    mine = bpy.data.images.new("MyFace", 64, 64)
    _paint(mine)
    tex().image = mine
    bpy.ops.lowpoly_uv.setup()
    assert len(_painted_images()) == 3
    # the backups must also survive saving and reopening the .blend
    path = os.path.join(tempfile.mkdtemp(), "t.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    assert len(_painted_images()) == 3, [i.name for i in bpy.data.images]
    assert "MyFace" in [i.name for i in _painted_images()]


@test
def setup_untouched_grid_is_reused():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    for size in ("512", "256", "1024"):
        bpy.ops.lowpoly_uv.setup(size=size)
        assert [i.name for i in bpy.data.images] == ["Cube_ColorGrid"]
        assert bpy.data.images[0].size[0] == int(size)


# --------------------------------------------------------------------------- match model / fill / density

def character():
    """Several parts with awkward transforms: rotated, scaled, negative scale, triangles."""
    reset()
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, location=(0, 0, 3), rotation=(0.3, 0.2, 0.5))
    bpy.context.object.name = "Head"
    bpy.ops.mesh.primitive_cube_add(location=(0, 0, 1), scale=(0.8, 0.4, 1))
    bpy.context.object.name = "Torso"
    bpy.ops.mesh.primitive_cylinder_add(vertices=6, location=(2, 0, 1), scale=(-0.3, -0.3, -1),
                                        rotation=(0, 0.8, 0))
    bpy.context.object.name = "Arm"
    bpy.ops.mesh.primitive_monkey_add(location=(0, 0, -2), rotation=(1.1, 0, 0))
    bpy.context.object.name = "Monkey"
    bpy.context.view_layer.update()
    objs = [bpy.data.objects[n] for n in ("Head", "Torso", "Arm", "Monkey")]
    pick(*objs)
    return objs


def pick(*objs):
    bpy.ops.object.select_all(action='DESELECT')
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]


def uvs_of(obj):
    return [tuple(uv) for f in atlas.load(obj).faces for uv in f.uv]


def assert_clean(objs, size=512):
    bad = {k: len(v) for k, v in atlas.find_problems([atlas.load(o) for o in objs], size).items() if v}
    assert not bad, bad


def photo_scales(obj):
    """Scale of every face against its photo; asserts each face is an exact upright copy of it."""
    out = []
    for f in atlas.load(obj).faces:
        assert f.view, "face was not unwrapped"
        v = (f.view - 1) & 7
        photo = [atlas.project(p, v) for p in f.co]
        size = max((p - photo[0]).length for p in photo)
        k = max((uv - f.uv[0]).length for uv in f.uv) / size
        for p, uv in zip(photo, f.uv):
            err = ((p - photo[0]) * k - (uv - f.uv[0])).length
            assert err < 2e-3 * size * k, f"{obj.name} face {f.index} differs from the photo by {err}"
        out.append(k)
    return out


@test
def match_model_is_photo():
    objs = character()
    assert bpy.ops.lowpoly_uv.match_model() == {'FINISHED'}
    assert_clean(objs)
    scales = [k for o in objs for k in photo_scales(o)]
    assert max(scales) / min(scales) < 1.005, (min(scales), max(scales))  # one scale for everything
    assert len({o[atlas_ops.GROUP] for o in objs}) == 1


@test
def match_model_selected_faces_only():
    objs = character()
    torso = objs[1]
    pick(torso)
    bm, uv = edit(torso)
    select(torso, bm, [bm.faces[0], bm.faces[1]], bm.faces[0])
    for f in bm.faces:
        f.select_set(f.index < 2)
    assert bpy.ops.lowpoly_uv.match_model() == {'FINISHED'}
    assert [bool(f.view) for f in atlas.load(torso).faces] == [True, True] + [False] * 4
    assert_clean([torso])


@test
def match_model_front_bias():
    """A face seen at 50 degrees joins the front photo only with enough bias."""
    n = Vector((math.sin(math.radians(50)), -math.cos(math.radians(50)), 0))
    assert atlas.best_view(n, 0.0) == 2 and atlas.best_view(n, 0.25) == 0


@test
def fill_texture_margins():
    objs = character()
    bpy.ops.lowpoly_uv.match_model()
    for gap, ogap in ((2, 10), (6, 6), (0, 0)):
        assert bpy.ops.lowpoly_uv.fill_texture(gap=gap, object_gap=ogap) == {'FINISHED'}
        assert_clean(objs)
        boxes = []
        for o in objs:
            pts = uvs_of(o)
            b = (min(p[0] for p in pts) * 512, min(p[1] for p in pts) * 512,
                 max(p[0] for p in pts) * 512, max(p[1] for p in pts) * 512)
            assert min(b[:2]) > gap - 0.01 and max(b[2:]) < 512 - gap + 0.01, b
            boxes.append(b)
        for i, a in enumerate(boxes):  # objects keep to separate blocks, object margin apart
            for b in boxes[i + 1:]:
                dist = max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])
                assert dist > max(gap, ogap) - 0.01, (dist, gap, ogap)
        # the islands of one object keep the face margin: grow each by half of it, none may touch
        for o in objs:
            md = atlas.load(o)
            pieces = [(ids, uv) for ids, uv in atlas.build_pieces(md)]
            pts = [[(p.x * 512, p.y * 512) for i in ids for p in md.faces[i].uv] for ids, _ in pieces]
            for i, a in enumerate(pts):
                for b in pts[i + 1:]:
                    d = min(max(abs(p[0] - q[0]), abs(p[1] - q[1])) for p in a for q in b)
                    assert d > gap - 0.02, (o.name, d, gap)


@test
def fill_texture_separates_stacked_and_flipped():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    a = bpy.context.object
    for loop in a.data.uv_layers.active.data:  # upside down and mirrored
        loop.uv = (loop.uv.x * -0.3, loop.uv.y * -0.3 * -1)
    b = a.copy()
    b.data = a.data.copy()
    b.location.x = 4
    bpy.context.collection.objects.link(b)
    bpy.context.view_layer.update()
    pick(a, b)
    assert atlas.find_problems([atlas.load(a), atlas.load(b)])["flipped"]
    bpy.ops.lowpoly_uv.fill_texture()
    assert_clean([a, b])


@test
def fill_texture_unwrapped_upright():
    """Islands from a normal unwrap are turned to stand like the model."""
    reset()
    bpy.ops.mesh.primitive_plane_add(rotation=(math.pi / 2, 0, 0))  # faces the front
    o = bpy.context.object
    bpy.context.view_layer.update()
    for angle in (0.7, math.pi / 2, 3.0):
        c, s = math.cos(angle), math.sin(angle)
        for l, p in zip(o.data.uv_layers.active.data, ((0, 0), (1, 0), (1, 1), (0, 1))):
            l.uv = (c * p[0] - s * p[1], s * p[0] + c * p[1])
        bpy.ops.lowpoly_uv.fill_texture()
        f = atlas.load(o).faces[0]
        for p, uv in zip(f.co, f.uv):
            assert (p.x > 0) == (uv.x > 0.5) and (p.z > 0) == (uv.y > 0.5), (angle, p, uv)


@test
def fill_texture_never_unwrapped():
    objs = character()
    for o in objs:
        while o.data.uv_layers:
            o.data.uv_layers.remove(o.data.uv_layers[0])
    assert bpy.ops.lowpoly_uv.fill_texture() == {'FINISHED'}
    assert_clean(objs)


@test
def fill_texture_errors():
    character()
    expect_error(lambda: bpy.ops.lowpoly_uv.fill_texture(size="256", gap=64), "don't fit")
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = None
    expect_error(bpy.ops.lowpoly_uv.fill_texture, "Select one or more mesh")


@test
def density_object_slider():
    objs = character()
    s = bpy.context.scene.lowpoly_uv
    bpy.ops.lowpoly_uv.match_model()
    pick(objs[0])  # only the head is selected; the others must make room
    s.density = 2.0
    assert abs(s.density - 2.0) < 1e-6
    assert_clean(objs)
    head, rest = photo_scales(objs[0]), [k for o in objs[1:] for k in photo_scales(o)]
    assert abs(min(head) / max(rest) - 2) < 0.02 and abs(max(head) / min(rest) - 2) < 0.02
    pick(objs[1])
    assert s.density == 1.0  # the slider shows the selected object's own value


@test
def density_faces_and_back():
    objs = character()
    bpy.ops.lowpoly_uv.match_model()
    islands = len(atlas.build_pieces(atlas.load(objs[3])))
    pick(objs[3])
    bm, uv = edit(objs[3])
    ids = [f.index for f in bm.faces if f.index % 7 == 0]
    for f in bm.faces:
        f.select_set(False)
    for i in ids:
        bm.faces[i].select_set(True)
    ids = [f.index for f in bm.faces if f.select]
    bpy.ops.lowpoly_uv.set_density(density=1.5)
    assert_clean(objs)
    scales = photo_scales(objs[3])
    lo = min(scales)
    for i, k in enumerate(scales):
        assert abs(k / lo - (1.5 if i in ids else 1)) < 0.02, (i, k / lo)
    bpy.ops.lowpoly_uv.set_density(density=1.0)
    assert_clean(objs)
    assert len(atlas.build_pieces(atlas.load(objs[3]))) == islands  # the cut-out faces rejoined


def true_densities(obj, ids=None):
    """sqrt(UV area / area on the model) of every island (with a face in ids)."""
    md = atlas.load(obj)
    return [math.sqrt(sum(abs(atlas._poly_area(md.faces[i].uv)) for i in isl)
                      / sum(md.faces[i].area for i in isl))
            for isl in atlas.uv_islands(md) if ids is None or set(ids) & set(isl)]


def spread(values):
    return max(values) / min(values)


@test
def equalize_objects_and_fill():
    objs = character()
    bpy.ops.lowpoly_uv.match_model()
    for o, k in zip(objs, (1, 0.4, 0.7, 0.9)):  # somebody scaled the islands by hand
        md = atlas.load(o)
        for f in md.faces:
            f.uv = [uv * k for uv in f.uv]
        atlas.store(md)
    every = lambda: [d for o in objs for d in true_densities(o)]  # noqa: E731
    area = lambda: sum(abs(atlas._poly_area(f.uv)) for o in objs for f in atlas.load(o).faces)  # noqa: E731
    before = area()
    assert spread(every()) > 2
    assert bpy.ops.lowpoly_uv.equalize() == {'FINISHED'}
    assert spread(every()) < 1.001, spread(every())
    assert abs(area() / before - 1) < 1e-3  # same room in total
    bpy.ops.lowpoly_uv.fill_texture()
    assert_clean(objs)
    assert spread(every()) < 1.01, spread(every())  # the layout remembers it


@test
def equalize_selected_faces_only():
    for sync in (True, False):
        objs = character()
        bpy.context.scene.tool_settings.use_uv_select_sync = sync
        bpy.ops.lowpoly_uv.match_model()
        obj = objs[0]
        pick(obj)
        bm, uv = edit(obj)
        for o in objs[1:]:
            o.select_set(True)  # selected, but not in Edit Mode: must stay as they are
        islands = atlas.uv_islands(atlas.load(obj))
        chosen = islands[:3]
        for k, isl in enumerate(chosen):
            for i in isl:
                for l in bm.faces[i].loops:
                    l[uv].uv *= 0.5 + 0.2 * k
        for f in bm.faces:
            f.select_set(False)
        ids = [isl[0] for isl in chosen]  # one face of each is enough
        bpy.context.tool_settings.mesh_select_mode = (False, False, True)
        for i in ids:
            bm.faces[i].select_set(True)
        bmesh.update_edit_mesh(obj.data)
        others = [uvs_of(o) for o in objs[1:]]
        rest = [i for isl in islands[3:] for i in isl]
        faces = atlas.load(obj).faces
        old = {i: [tuple(p) for p in faces[i].uv] for i in rest}
        assert spread(true_densities(obj, ids)) > 1.05
        assert bpy.ops.lowpoly_uv.equalize() == {'FINISHED'}
        assert spread(true_densities(obj, ids)) < 1.001
        faces = atlas.load(obj).faces
        assert old == {i: [tuple(p) for p in faces[i].uv] for i in rest}  # nothing else moved
        assert others == [uvs_of(o) for o in objs[1:]]
        bpy.ops.mesh.select_all(action='DESELECT')
        expect_error(bpy.ops.lowpoly_uv.equalize, "No faces selected")
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        bm.faces[ids[0]].select_set(True)
        bmesh.update_edit_mesh(obj.data)
        expect_error(bpy.ops.lowpoly_uv.equalize, "at least two")


@test
def density_undo_other_objects():
    """Undo in Edit Mode must also bring back the objects that are not being edited."""
    objs = character()
    bpy.ops.lowpoly_uv.match_model()
    pick(objs[1])
    edit(objs[1])
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.ed.undo_push(message="start")
    names = [o.name for o in objs]
    snap = lambda: {n: uvs_of(bpy.data.objects[n]) for n in names}  # noqa: E731
    same = lambda a, b: all(abs(x - y) < 1e-6 for n in names  # noqa: E731
                            for p, q in zip(a[n], b[n]) for x, y in zip(p, q))
    states = [snap()]
    for value in (2.0, 4.0):
        bpy.ops.lowpoly_uv.set_density(density=value)
        bpy.ops.ed.undo_push(message="density")
        states.append(snap())
    assert not same(states[0], states[1]) and not same(states[1], states[2])
    for want in (1, 0):
        bpy.ops.ed.undo()
        assert same(snap(), states[want]), f"undo to state {want}"
        assert_clean([bpy.data.objects[n] for n in names])
    for want in (1, 2):
        bpy.ops.ed.redo()
        assert same(snap(), states[want]), f"redo to state {want}"


@test
def check_finds_problems():
    objs = character()
    bpy.ops.lowpoly_uv.match_model()
    md = atlas.load(objs[1])
    md.faces[0].uv = [uv.copy() for uv in md.faces[1].uv]
    for uv in md.faces[2].uv:
        uv.x += 3
    md.faces[3].uv = [Vector((0.5, 0.5))] * 4
    atlas.store(md)
    bad = atlas.find_problems([atlas.load(o) for o in objs])
    assert {i for _, i in bad["overlapping"]} >= {0, 1} and len(bad["outside"]) == 1
    assert len(bad["collapsed"]) == 1
    assert bpy.ops.lowpoly_uv.check() == {'FINISHED'}


# --------------------------------------------------------------------------- one click / groups / picture

BODY = {"Feet": (0, 0, 0.1), "Leg": (0, 0, 0.6), "thighs": (0, 0, 1.1), "chest.001": (0, 0, 1.6),
        "arm": (1, 0, 1.6), "hand": (2, 0, 1.6), "neck": (0, 0, 2), "fece": (0, 0, 2.5)}


def body():
    reset()
    for name, at in BODY.items():
        bpy.ops.mesh.primitive_cube_add(location=at, scale=(0.3, 0.2, 0.2))
        bpy.context.object.name = name
    bpy.context.view_layer.update()
    return [bpy.data.objects[n] for n in BODY]


def uv_box(obj):
    pts = uvs_of(obj)
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


@test
def one_click_body_layout():
    objs = body()
    bpy.ops.object.select_all(action='DESELECT')  # nothing selected: takes all visible meshes
    assert bpy.ops.lowpoly_uv.one_click() == {'FINISHED'}
    assert_clean(objs)
    b = {o.name: uv_box(o) for o in objs}
    assert b["fece"][0] < 0.02 and all(b[n][0] > b["fece"][2] for n in BODY if n != "fece")
    assert b["Feet"][2] < min(b[n][0] for n in ("Leg", "hand", "thighs", "chest.001"))
    assert b["Leg"][2] < b["hand"][0] and b["arm"][2] < b["neck"][0]
    assert b["Leg"][1] > b["thighs"][3] and b["thighs"][1] > b["chest.001"][3] > b["arm"][3]
    head = photo_scales(bpy.data.objects["fece"])[0]
    assert abs(head / photo_scales(bpy.data.objects["arm"])[0] - 2) < 0.02
    assert len({o.data.materials[0] for o in objs}) == 1  # one shared texture
    # the arrangement stays when the slider is used afterwards
    pick(bpy.data.objects["hand"])
    bpy.context.scene.lowpoly_uv.density = 1.5
    assert_clean(objs)
    assert uv_box(objs[0])[0] > uv_box(bpy.data.objects["fece"])[2]


@test
def one_click_repeatable_and_unknown_names():
    objs = body()
    bpy.ops.lowpoly_uv.one_click()
    first = [uvs_of(o) for o in objs]
    bpy.ops.lowpoly_uv.one_click()
    assert all(abs(a - b) < 1e-5 for u, o in zip(first, objs) for p, q in zip(u, uvs_of(o)) for a, b in zip(p, q))
    for i, o in enumerate(objs):
        o.name = f"Cube{i}"
    assert bpy.ops.lowpoly_uv.one_click() == {'FINISHED'}
    assert_clean(objs)


@test
def one_click_keeps_existing_materials():
    objs = body()
    mine = bpy.data.materials.new("Mine")
    objs[0].data.materials.append(mine)
    bpy.ops.lowpoly_uv.one_click()
    assert objs[0].data.materials[0] == mine and objs[1].data.materials[0].name == "fece_UV"


@test
def body_parts_by_name():
    for name, part in (("fece", "head"), ("Head.001", "head"), ("chest.001", "chest"), ("hand_L", "hands"),
                       ("Forearm", "arms"), ("thighs", "hips"), ("Leg", "legs"), ("Boots", "feet"),
                       ("Neck", "neck"), ("Sword", "other")):
        assert atlas.body_part(name) == part, (name, atlas.body_part(name))


@test
def groups_overlay_data():
    body()
    bpy.ops.lowpoly_uv.one_click()
    assert bpy.context.scene.lowpoly_uv.show_groups
    found = overlay.groups(bpy.context, False)
    assert [g["name"] for g in found] == list(BODY)
    assert len({g["color"] for g in found}) == 8 and all(list(g["tris"]) == [g["color"]] for g in found)
    for g in found:  # the model gets the same colors
        assert all(abs(a - b) < 1e-5 for a, b in zip(bpy.data.objects[g["name"]].color, g["color"]))
    assert len({c for g in overlay.groups(bpy.context, True) for c in g["tris"]}) == 6  # one per view


@test
def nothing_reads_the_mesh_while_a_tool_runs():
    """bmesh.from_edit_mesh() during a drag moves the UVs in memory and crashes Blender."""
    objs = body()
    bpy.ops.lowpoly_uv.one_click()
    s = bpy.context.scene.lowpoly_uv
    bpy.context.view_layer.objects.active = objs[0]
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    density = s.density
    overlay.groups(bpy.context, False)
    real, running = bmesh.from_edit_mesh, uv_core.tool_running

    def forbidden(_me):
        raise AssertionError("read the mesh during a drag")
    try:
        bmesh.from_edit_mesh, uv_core.tool_running = forbidden, lambda: True
        overlay._changed()
        assert overlay._refresh() == overlay.WAIT  # looks again later
        assert overlay._cache  # frames and names stay
        assert atlas_ops.read_density(bpy.context) == density
    finally:
        bmesh.from_edit_mesh, uv_core.tool_running = real, running
    assert not uv_core.tool_running()
    bm = bmesh.from_edit_mesh(objs[0].data)
    uv = bm.loops.layers.uv.active
    for f in bm.faces:
        for l in f.loops:
            l[uv].uv.x += 0.25
    before = overlay._cache[overlay._key(bpy.context, False)][0]["box"][0]
    after = overlay.groups(bpy.context, False)[0]["box"][0]
    assert abs(after - before - 0.25) < 1e-5  # catches up afterwards
    bpy.ops.object.mode_set(mode='OBJECT')


@test
def picture_matches_layout():
    import tempfile
    objs = body()
    folder = tempfile.mkdtemp()
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(folder, "char.blend"))
    for size in ("256", "512", "1024"):
        bpy.ops.lowpoly_uv.one_click(size=size)
        n = int(size)
        assert tuple(bpy.data.images["UV Color Map"].size) == (n, n)
        px = picture.texture_map([atlas.load(o) for o in objs], n)
        for k, o in enumerate(objs):
            for f in atlas.load(o).faces:
                c = sum(f.uv, Vector((0, 0))) / len(f.uv)
                want = [1 + (v - 1) * picture.OBJECT_ALPHA for v in picture.object_color(k)]
                got = px[int(c.y * n), int(c.x * n)]
                assert max(abs(a - b) for a, b in zip(got, want)) < 0.02, (o.name, got, want)
    files = {"char.blend", "char_UV_Picture.png", "char_UV_Color_Map.png"}
    assert {f for f in os.listdir(folder) if not f.endswith("1")} == files
    # painting on the color map and saving it: the next picture must not overwrite it
    img = bpy.data.images["UV Color Map"]
    _paint(img)
    img.save()
    bpy.ops.lowpoly_uv.picture(size="1024")
    assert os.path.exists(os.path.join(folder, "char_UV_Color_Map_2.png"))
    again = bpy.data.images.load(os.path.join(folder, "char_UV_Color_Map.png"))
    assert abs(again.pixels[0] - 0.25) < 0.01, "painted file was overwritten"
    _paint(bpy.data.images["UV Color Map"])  # painted, not saved
    bpy.ops.lowpoly_uv.picture(size="1024")
    assert len(_painted_images()) >= 2


@test
def picture_needs_layout():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    expect_error(bpy.ops.lowpoly_uv.picture, "No layout yet")
    expect_error(bpy.ops.lowpoly_uv.color_model, "No layout yet")


# --------------------------------------------------------------------------- panel

@test
def panel_registered():
    assert hasattr(bpy.types, "LPUV_PT_panel")
    p = bpy.types.LPUV_PT_panel
    assert p.bl_space_type == 'IMAGE_EDITOR' and p.bl_region_type == 'UI'
    assert bpy.context.scene.lowpoly_uv.texture_size == '512'


class FakeLayout:
    """Stands in for UILayout: checks every property, operator, argument and icon the panels use."""
    ICONS = bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"].enum_items.keys()
    used = set()

    def _icon(self, kw):
        assert kw.get("icon", "NONE") in self.ICONS, kw

    def box(self):
        return self

    def row(self, **kw):
        return self

    column = row

    def label(self, **kw):
        self._icon(kw)

    def prop(self, data, name, **kw):
        assert name in data.bl_rna.properties, name
        getattr(data, name)
        self._icon(kw)

    def operator(self, idname, **kw):
        self._icon(kw)
        self.used.add(idname)
        props = getattr(bpy.ops.lowpoly_uv, idname.split(".")[1]).get_rna_type().properties

        class Args:
            def __setattr__(self, name, value):
                assert name in props, f"{idname} has no {name}"
        return Args()


@test
def panels_draw():
    character()
    s = bpy.context.scene.lowpoly_uv
    s.show_groups = True
    for region in ('FULL', 'CUSTOM'):
        s.pack_region = region
        for name in ("LPUV_PT_panel", "LPUV_PT_panel_3d", "LPUV_PT_manual"):
            class Stub:
                layout = FakeLayout()
            getattr(bpy.types, name).draw(Stub(), bpy.context)
    s.pack_region = 'FULL'
    assert len(FakeLayout.used) == 12, FakeLayout.used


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
