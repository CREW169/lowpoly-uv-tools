# SPDX-License-Identifier: GPL-3.0-or-later
"""Color harmony without Blender: plain sRGB tuples (0 to 1) in and out.

Everything is computed in OKLCH (lightness, chroma, hue), where equal numbers look equally
strong, so turning a hue does not make the color look lighter or darker.
"""
import math
import random
import re

MAX_COLORS = 16
NEUTRAL = 0.02      # below this chroma a color is a grey and its hue does not matter
LOCK_FIT = 20.0     # degrees a locked color may be off a rule before the rule is dropped

# id, name, hues of the rule in degrees from its base
RULES = (
    ('MONO', "One Hue", (0,)),
    ('ANALOGOUS', "Analogous", (0, -30, 30)),
    ('COMPLEMENT', "Complementary", (0, 180)),
    ('SPLIT', "Split Complement", (0, 150, 210)),
    ('TRIAD', "Triad", (0, 120, 240)),
    ('RECTANGLE', "Rectangle", (0, 60, 180, 240)),
    ('SQUARE', "Square", (0, 90, 180, 270)),
)


# --------------------------------------------------------------------------- conversion

def _linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gamma(c):
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def rgb_to_lab(rgb):
    r, g, b = (_linear(c) for c in rgb)
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def rgb_to_lch(rgb):
    l, a, b = rgb_to_lab(rgb)
    return l, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def _lch_to_linear(l, c, h):
    a, b = c * math.cos(math.radians(h)), c * math.sin(math.radians(h))
    x = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3
    y = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3
    z = (l - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (4.0767416621 * x - 3.3077115913 * y + 0.2309699292 * z,
            -1.2684380046 * x + 2.6097574011 * y - 0.3413193965 * z,
            -0.0041960863 * x - 0.7034186147 * y + 1.7076147010 * z)


def lch_to_rgb(l, c, h):
    """The color, with only as much chroma as the screen can show at this lightness and hue."""
    l = min(max(l, 0.0), 1.0)

    def fits(chroma):
        return all(-1e-4 <= v <= 1 + 1e-4 for v in _lch_to_linear(l, chroma, h))

    if not fits(c):
        lo, hi = 0.0, c
        for _ in range(18):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if fits(mid) else (lo, mid)
        c = lo
    return tuple(_gamma(min(max(v, 0.0), 1.0)) for v in _lch_to_linear(l, c, h))


def to_hex(rgb):
    return "".join(f"{round(min(max(c, 0.0), 1.0) * 255):02X}" for c in rgb)


def from_hex(text):
    """The color of '#RRGGBB', 'RRGGBB' or '#RGB', or None."""
    text = text.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        return None
    return tuple(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))


def parse_colors(text):
    """Every color in a text: a Coolors link, or hex codes with anything between them."""
    found = re.findall(r"(?<![0-9a-zA-Z])[0-9a-fA-F]{6}(?![0-9a-zA-Z])", text)
    return [from_hex(h) for h in found]


def hue_gap(a, b):
    return abs((a - b + 180) % 360 - 180)


def distance(a, b):
    """How different two colors look (OKLab distance; 0.1 is clearly different)."""
    return math.dist(rgb_to_lab(a), rgb_to_lab(b))


# --------------------------------------------------------------------------- harmonize

def _assign(hues, free, fixed):
    """Give every free color a rule hue: {index: hue}, or None if a rule hue stays unused.

    fixed are the hues of locked colors. Hues nobody covers yet take the color that has to turn
    least; all other colors go to their nearest hue.
    """
    def nearest(h):
        return min(range(len(hues)), key=lambda k: hue_gap(hues[k], h))

    open_slots = set(range(len(hues))) - {nearest(h) for h in fixed}
    left, out = dict(free), {}
    if len(open_slots) > len(left):
        return None
    while open_slots:
        i, k = min(((i, k) for i in left for k in open_slots),
                   key=lambda p: hue_gap(left[p[0]], hues[p[1]]))
        out[i] = hues[k]
        open_slots.remove(k)
        del left[i]
    for i, h in left.items():
        out[i] = hues[nearest(h)]
    return out


def _rule_fits(offsets, fixed, step=5):
    """Base hues at which every locked hue lies on (or close to) the rule, best fit included."""
    bases = {float(b) for b in range(0, 360, step)}
    bases.update((h - o) % 360 for h in fixed for o in offsets)
    out = []
    for base in bases:
        hues = [(base + o) % 360 for o in offsets]
        off = [min(hue_gap(h, k) for k in hues) for h in fixed]
        if not off or max(off) <= LOCK_FIT:
            out.append((base, hues, sum(off)))
    return out


def harmonize(colors, locked, seed=0, per_rule=2):
    """Palettes that follow a color rule, as [(name, colors)]. Locked colors never change.

    Unlocked colors keep their lightness and strength and only turn their hue; greys stay as they
    are. A rule is left out when the locked colors contradict it or there are too few colors to
    show it. Any seed but 0 gives other variants, with slightly different tones.
    """
    lch = [rgb_to_lch(c) for c in colors]
    fixed = [v[2] for v, k in zip(lch, locked) if k and v[1] >= NEUTRAL]
    free = {i: v[2] for i, (v, k) in enumerate(zip(lch, locked)) if not k and v[1] >= NEUTRAL}
    if not free:
        return []
    rng = random.Random(seed)
    seen = {tuple(map(to_hex, colors))}
    out = []

    def add(name, turned):
        result = list(colors)
        for i, hue in turned.items():
            l, c, _h = lch[i]
            if seed:
                l = min(max(l + rng.uniform(-0.07, 0.07), 0.12), 0.96)
                c *= rng.uniform(0.75, 1.3)
            result[i] = lch_to_rgb(l, c, hue)
        key = tuple(map(to_hex, result))
        if key in seen:
            return False
        seen.add(key)
        out.append((name, result))
        return True

    for _id, name, offsets in RULES:
        ranked = []
        for base, hues, off in _rule_fits(offsets, fixed):
            turned = _assign(hues, free, fixed)
            if turned:
                # Strong colors count more: turning them changes the palette most.
                cost = sum(hue_gap(free[i], h) * lch[i][1] for i, h in turned.items())
                ranked.append((cost + off, base, turned))
        if seed:
            rng.shuffle(ranked)
        else:
            ranked.sort(key=lambda r: r[:2])
        picked = []
        for _cost, _base, turned in ranked:
            if len(picked) == per_rule:
                break
            # A second option must look different, not be the first one a few degrees on.
            if all(max(hue_gap(turned[i], p[i]) for i in turned) >= 35 for p in picked):
                if add(name, turned):
                    picked.append(turned)
    if fixed:
        add("Follow Locked", {i: min(fixed, key=lambda k: hue_gap(k, h)) for i, h in free.items()})
    return out


def rank(colors, options):
    """Indices of the options, best first: closest to the original look, simpler rules preferred."""
    def cost(k):
        result = options[k]
        hues = {round(h / 15) % 24 for _l, c, h in map(rgb_to_lch, result) if c >= NEUTRAL}
        return sum(distance(a, b) for a, b in zip(colors, result)) / len(colors) + 0.004 * len(hues)
    return sorted(range(len(options)), key=cost)


# --------------------------------------------------------------------------- random colors

def _hue_pool(fixed, rng):
    """Hues that go with the kept colors: (hues still missing from the rule, all its hues)."""
    if not fixed:
        base = rng.uniform(0, 360)
        hues = [(base + o) % 360 for o in rng.choice(RULES)[2]]
        return list(hues), hues
    fitting = []
    for _id, _name, offsets in RULES:
        options = _rule_fits(offsets, fixed)
        if options:
            # Stay on the kept colors, not at the edge of what still counts as fitting.
            best = min(o[2] for o in options)
            fitting.append([o[1] for o in options if o[2] <= best + 1])
    if fitting:
        hues = rng.choice(rng.choice(fitting))
    else:  # the kept colors follow no rule: repeat their hues or use their opposites
        hues = [(h + o) % 360 for h in fixed for o in (0, 180)]
    missing = [h for h in hues if min(hue_gap(h, f) for f in fixed) > LOCK_FIT]
    return missing, hues


def generate(colors, replace, seed=None):
    """New random colors at the indices in replace, coherent with all the others."""
    rng = random.Random(seed)
    result = list(colors)
    kept = [c for i, c in enumerate(colors) if i not in replace]
    kept_lch = [rgb_to_lch(c) for c in kept]
    missing, hues = _hue_pool([v[2] for v in kept_lch if v[1] >= NEUTRAL], rng)
    rng.shuffle(missing)
    # About a third of a palette is calm: greys, near-black, near-white.
    greys = round(len(colors) / 3) - sum(v[1] < 0.04 for v in kept_lch)
    order = list(replace)
    rng.shuffle(order)
    for n, i in enumerate(order):
        calm = n >= len(order) - max(greys, 0) and (len(order) > 1 or rng.random() < 0.5)
        hue = missing.pop() if missing and not calm else rng.choice(hues)
        best = None
        for _ in range(40):
            if calm:
                l, c = rng.choice((rng.uniform(0.18, 0.38), rng.uniform(0.5, 0.96))), rng.uniform(0.004, 0.03)
            else:
                l, c = rng.uniform(0.38, 0.88), rng.uniform(0.07, 0.2)
            rgb = lch_to_rgb(l, c, (hue + rng.uniform(-6, 6)) % 360)
            gap = min((distance(rgb, k) for k in kept), default=1.0)
            if best is None or gap > best[0]:
                best = (gap, rgb)
            if gap >= 0.14:
                break
        result[i] = best[1]
        kept.append(best[1])
    return result
