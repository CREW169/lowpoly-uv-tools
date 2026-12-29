"""Background-mode tests for Palette Harmony.

Run:  blender -b --factory-startup --python tests/run_palette_tests.py
Exits with code 1 if any test fails.
"""
import os
import random
import sys
import tempfile
import traceback

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import palette_harmony  # noqa: E402
from palette_harmony import harmony, palette_png  # noqa: E402

palette_harmony.register()
OPS = bpy.ops.palette_harmony
KNIGHT_V2 = harmony.parse_colors("666666-C8C8C8-DFBB16-0A0605-9DEBFF-B06538-806E62")
KNIGHT = harmony.parse_colors("202020-289BF3-008DD5-FAC710")
TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def palette(colors, locks=()):
    pal = bpy.context.scene.palette_harmony
    palette_harmony._replace(pal, colors)
    for i in locks:
        pal.colors[i].lock = True
    return pal


def codes(colors):
    return [harmony.to_hex(c) for c in colors]


def expect_error(call, contains):
    try:
        call()
    except RuntimeError as ex:
        assert contains.lower() in str(ex).lower(), f"wrong error: {ex}"
        return
    raise AssertionError(f"expected error containing {contains!r}")


@test
def color_conversion_round_trip():
    rng = random.Random(1)
    for _ in range(500):
        rgb = tuple(rng.random() for _ in range(3))
        assert harmony.to_hex(harmony.lch_to_rgb(*harmony.rgb_to_lch(rgb))) == harmony.to_hex(rgb)
    # Published OKLCH value of pure red
    l, c, h = harmony.rgb_to_lch((1, 0, 0))
    assert abs(l - 0.628) < 0.001 and abs(c - 0.2577) < 0.001 and abs(h - 29.23) < 0.1


@test
def out_of_gamut_keeps_lightness():
    for hue in range(0, 360, 15):
        l, _c, h = harmony.rgb_to_lch(harmony.lch_to_rgb(0.8, 0.4, hue))
        assert abs(l - 0.8) < 0.01 and harmony.hue_gap(h, hue) < 2


@test
def options_follow_their_rule():
    for colors in (KNIGHT, KNIGHT_V2):
        for seed in (0, 1, 2):
            options = harmony.harmonize(colors, [False] * len(colors), seed)
            assert len(options) >= 5, len(options)
            assert len({tuple(codes(c)) for _n, c in options}) == len(options)
            for name, result in options:
                offsets = next(o for _i, n, o in harmony.RULES if n == name)
                hues = [h for _l, c, h in map(harmony.rgb_to_lch, result) if c >= 0.03]
                assert any(all(min(harmony.hue_gap(h, b / 2 + o) for o in offsets) < 4 for h in hues)
                           for b in range(720)), (name, hues)


@test
def locked_colors_never_change():
    rng = random.Random(3)
    for n in range(150):
        colors = [tuple(rng.random() for _ in range(3)) for _ in range(rng.randint(2, 9))]
        locked = [rng.random() < 0.5 for _ in colors]
        results = [c for _n, c in harmony.harmonize(colors, locked, n % 3)]
        results.append(harmony.generate(colors, [i for i, k in enumerate(locked) if not k], n))
        for result in results:
            assert all(a == b for a, b, k in zip(result, colors, locked) if k)
            assert all(0 <= v <= 1 for c in result for v in c)


@test
def lightness_kept_and_locks_shape_options():
    options = harmony.harmonize(KNIGHT, [False, True, False, False])
    assert len(options) >= 3
    for _name, result in options:
        for a, b in zip(KNIGHT, result):
            assert abs(harmony.rgb_to_lab(a)[0] - harmony.rgb_to_lab(b)[0]) < 0.02
    # Locked blue and yellow are opposite: no one-hue or analogous palette can contain both.
    names = {n for n, _c in harmony.harmonize(KNIGHT, [False, True, False, True])}
    assert "Follow Locked" in names and not names & {"One Hue", "Analogous"}, names


@test
def random_colors_are_coherent():
    for seed in range(200):
        rng = random.Random(seed)
        kept = harmony.lch_to_rgb(0.6, 0.15, rng.uniform(0, 360))
        result = harmony.generate([kept] + [(0, 0, 0)] * 4, [1, 2, 3, 4], seed)
        base = harmony.rgb_to_lch(kept)[2]
        for l, c, h in map(harmony.rgb_to_lch, result[1:]):
            if c >= 0.04:
                # all rule hues are multiples of 30 degrees apart; colors vary by 6
                assert abs((harmony.hue_gap(h, base) + 15) % 30 - 15) < 9, (seed, base, h)
        for i, a in enumerate(result):
            assert all(harmony.distance(a, b) > 0.05 for b in result[:i]), (seed, codes(result))


@test
def random_operator_and_add():
    pal = palette(KNIGHT, locks=[1])
    assert OPS.random(seed=5) == {'FINISHED'}
    now = codes(palette_harmony._colors(pal))
    assert now[1] == codes(KNIGHT)[1] and now != codes(KNIGHT)
    OPS.random(index=0, seed=6)
    assert codes(palette_harmony._colors(pal))[1:] == now[1:]
    OPS.add(seed=2)
    assert len(pal.colors) == 5 and not pal.colors[4].lock
    assert codes(palette_harmony._colors(pal))[1:4] == now[1:]
    for c in pal.colors:
        c.lock = True
    expect_error(lambda: OPS.random(), "locked")
    expect_error(lambda: OPS.harmonize(), "locked")
    pal.colors.clear()
    OPS.random(seed=1)
    assert len(pal.colors) == 5


@test
def harmonize_options_and_use():
    options = palette_harmony._Options
    pal = palette(KNIGHT_V2, locks=[2])
    OPS.harmonize()
    items = options.current(pal)
    assert items[0][0] == "Before" and len(items) > 4
    assert all(i[2] for i in items) or bpy.app.background
    OPS.use(codes=items[2][1])
    assert palette_harmony._codes(palette_harmony._colors(pal)) == items[2][1]
    assert options.current(pal) == items       # still there to compare
    OPS.harmonize(more=True)
    more = options.current(pal)
    assert more and more[0][1] == items[0][1] and [i[1] for i in more[1:]] != [i[1] for i in items[1:]]
    OPS.use(codes=more[0][1])
    assert codes(palette_harmony._colors(pal)) == codes(KNIGHT_V2)
    pal.colors[0].lock = True
    assert not options.current(pal)            # locks changed: suggestions are outdated
    palette([(0.2,) * 3, (0.7,) * 3])
    assert OPS.harmonize() == {'CANCELLED'}    # only greys


@test
def auto_picks_best_then_next():
    options = palette_harmony._Options
    options.clear()
    pal = palette(KNIGHT_V2, locks=[2])
    seen = []
    for _ in range(3):
        assert OPS.auto() == {'FINISHED'}
        seen.append(palette_harmony._codes(palette_harmony._colors(pal)))
        assert codes(palette_harmony._colors(pal))[2] == "DFBB16"
    items = options.current(pal)
    assert items[0][1] == "-".join(codes(KNIGHT_V2)) and len(set(seen)) == 3, seen

    def change(code):
        return sum(map(harmony.distance, KNIGHT_V2, harmony.parse_colors(code)))
    assert change(seen[0]) <= min(change(i[1]) for i in items[1:]) + 0.004 * 7 * 7
    for _ in range(len(items) - 1 - 3):
        OPS.auto()
    OPS.auto()                                 # after the last one, the best again
    assert palette_harmony._codes(palette_harmony._colors(pal)) == seen[0]
    OPS.use(codes=items[0][1])                 # from Before, Auto starts at the best
    OPS.auto()
    assert palette_harmony._codes(palette_harmony._colors(pal)) == seen[0]
    for c in pal.colors:
        c.lock = True
    expect_error(lambda: OPS.auto(), "locked")
    palette([(0.2,) * 3, (0.7,) * 3])
    assert OPS.auto() == {'CANCELLED'}


@test
def png_round_trip():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "knight v2.png")
        for colors in (KNIGHT_V2, KNIGHT, [KNIGHT[1]] * 2, (KNIGHT_V2 + KNIGHT) + KNIGHT_V2[:5]):
            pal = palette(colors)
            assert OPS.save(filepath=path, check_existing=False) == {'FINISHED'}
            pal.colors.clear()
            assert OPS.load(filepath=path) == {'FINISHED'}
            assert codes(palette_harmony._colors(pal)) == codes(colors)
            assert pal.title == "knight v2"
        # What other programs see: the pixels
        palette(KNIGHT_V2)
        OPS.save(filepath=path, check_existing=False)
        img = bpy.data.images.load(path)
        assert tuple(img.size) == (64, 64)
        px = list(img.pixels)
        for y in (0, 63):
            row = [tuple(px[(y * 64 + x) * 4:(y * 64 + x) * 4 + 4]) for x in range(64)]
            assert codes(palette_png.colors_of_row(row)) == codes(KNIGHT_V2)
        # Same picture without the stored text, as from another program
        plain = os.path.join(folder, "plain.png")
        img.filepath_raw, img.file_format = plain, 'PNG'
        img.save()
        bpy.data.images.remove(img)
        with open(plain, "rb") as f:
            data = f.read()
        if palette_png.stored_colors(data):
            start = data.index(b"tEXt" + palette_png.KEYWORD)
            data = data[:start] + b"tEXt" + b"x" + data[start + 5:]
            assert palette_png.stored_colors(data) is None
        assert codes(palette_harmony.read_picture(plain)) == codes(KNIGHT_V2)
        bad = os.path.join(folder, "bad.png")
        with open(bad, "wb") as f:
            f.write(b"not a picture")
        before = len(bpy.data.images)
        expect_error(lambda: OPS.load(filepath=bad), "could not load")
        assert len(bpy.data.images) == before


@test
def parse_links_and_codes():
    want = ["264653", "2A9D8F"]
    for text in ("https://coolors.co/264653-2a9d8f", "https://coolors.co/palette/264653-2a9d8f",
                 "#264653, #2A9D8F", "264653\n2a9d8f"):
        assert codes(harmony.parse_colors(text)) == want, text
    assert harmony.parse_colors("hello facades deadbeef") == []
    pal = palette(KNIGHT)
    pal.colors[0].hex = "#abc"
    assert pal.colors[0].hex == "#AABBCC"
    pal.colors[0].hex = "nonsense"
    assert pal.colors[0].hex == "#AABBCC"


@test
def order_and_remove():
    pal = palette(KNIGHT)
    a, b, c, d = codes(KNIGHT)
    OPS.move_up(index=1)
    assert codes(palette_harmony._colors(pal)) == [b, a, c, d]
    OPS.move_up(index=0)
    assert codes(palette_harmony._colors(pal)) == [a, c, d, b]
    OPS.remove(index=1)
    assert codes(palette_harmony._colors(pal)) == [a, d, b]


@test
def unregister_reregister():
    palette_harmony.unregister()
    assert not hasattr(bpy.types.Scene, "palette_harmony")
    palette_harmony.register()


# "-- 1/2" and "-- 2/2" run the halves separately, so they can run at the same time.
if "--" in sys.argv:
    part, parts = map(int, sys.argv[sys.argv.index("--") + 1].split("/"))
    TESTS = TESTS[part - 1::parts]

failed = 0
for fn in TESTS:
    try:
        fn()
        print(f"PASS {fn.__name__}")
    except Exception:
        failed += 1
        print(f"FAIL {fn.__name__}")
        traceback.print_exc()
print(f"\n{len(TESTS) - failed}/{len(TESTS)} passed")
sys.stdout.flush()
os._exit(1 if failed else 0)
