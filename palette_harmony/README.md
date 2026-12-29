# Palette Harmony (Blender 5.0+)

Color palettes in the sidebar: **N panel > Palette**, in the 3D View and the Image/UV Editor.

| Button | What it does |
|---|---|
| **Paste** / **Copy Link** | Takes a palette from a copied Coolors link (or hex codes), and gives one back. |
| **Lock** (per color) | The color is never changed by Harmonize or Random Colors. |
| **Harmonize** | Suggests palettes for several color rules (analogous, complementary, triad...). Unlocked colors only turn their hue and keep their lightness; greys stay. Rules that contradict the locked colors are left out. **Before** brings the old palette back. |
| **Auto** | Harmonizes and uses the best match right away: the harmony closest to your palette. Click again for the next best one. |
| **More Options** | Other suggestions for the same palette, with slightly different tones. |
| **Random Colors** | New colors for everything unlocked, matching the locked ones. The arrows next to a color replace only that one. |
| **Add Color** | Adds a color that matches all the others (up to 16). |
| **Save PNG** / **Load PNG** | 64 x 64 picture, one stripe per color in order. Loading also reads other PNGs with clean vertical stripes. |

Suggestions disappear when you edit a color or a lock; press Harmonize again. The palette is saved in the .blend file.

Build: `blender --command extension build --source-dir palette_harmony --output-dir dist`

Tests: `blender -b --factory-startup --python tests/run_palette_tests.py`
(add `-- 1/2` and `-- 2/2` to run the halves at the same time)
