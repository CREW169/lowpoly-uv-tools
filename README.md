# Low Poly UV Tools (Blender 5.0+)

A sidebar (**N panel > Low Poly UV**, in the UV Editor and the 3D View) for texturing low-poly characters.

## Workflow
Select all parts of the character in Object Mode, then:

| Step | Button | What it does |
|---|---|---|
| 1 | **Setup Material & Grid** | One shared material and color-grid texture (256 to 2048 px, Closest filtering) for the selected objects. Replaces slot 1 if taken, adds a UV map if missing. |
| 2 | **Match Model** | Unwraps like photos taken straight from the front, back, left, right, top and bottom (world axes, front = -Y). Each face keeps the shape and rotation seen in that view, at one common scale. Then lays out the texture (step 3). In Edit Mode only the selected faces are unwrapped again. **Prefer Front/Back** moves more slanted faces into the front and back photos; **Cut at My Seams** also splits at your seams. |
| 3 | **Fill Texture** | Lays out the existing islands of all objects without overlaps, as large as fits, all at the same scale. Each object stays together in its own block. **Face Margin** separates islands, **Object Margin** separates objects. **Upright** turns and un-mirrors islands to stand like the model. Works with your own unwraps too. |
| 4 | **Density** | Slider (or 0.5x to 2x buttons) for the selected objects, or the selected faces in Edit Mode. 2x = twice the pixels in each direction. The texture is laid out again, so everything else shrinks a little. |
| | **Check UVs** | Reports overlapping, mirrored, collapsed and out-of-texture faces; selects them in Edit Mode. |

**Lay Out: Whole Texture** remembers which objects share a texture, so changing one of them moves the others out of the way.

Good to know:
- Paint does not follow the UVs. Finish unwrapping and density before painting.
- Slanted faces look narrower in a straight-on photo, so they get fewer pixels than their real size. Raise their density if needed.
- Apply Mirror modifiers first if both halves need their own texture.

## Manual Tools (closed sub-panel, UV Editor)
For islands you seam and unwrap yourself.

| Button | What it does |
|---|---|
| **Straighten & Follow Quads** | Turns the *active* quad's UVs into an axis-aligned rectangle (same centre, average edge lengths, snapped to the nearest 90°), then runs Follow Active Quads on that face's whole UV island. Other islands are not touched. |
| **Copy UVs to Matching Groups** | Select the source faces (including the active face) plus one or more separate target groups with the same topology. UVs are copied corner-for-corner. **Mirror X**: targets are mirror images across local X (left/right halves). **Flip U**: flip the copied UVs horizontally. Non-matching groups are skipped with a warning. |
| **Pack into Region** | Packs the selected islands (grown to whole islands) into Full, a half, a quarter or a custom rectangle. **Margin (px)** is converted using the texture size and applies between islands and at the region edge. Rotation is only used for square regions (it would distort islands in non-square ones). **Shape**: Box (fast, default) packs by bounding boxes; Exact (slow) packs by real outlines and can take many seconds on L- or cross-shaped islands. |

All operators support Undo and the Adjust Last Operation (F9) panel, and report clear errors
(no active face, not a quad, no UV map, collapsed UVs, nothing selected, topology mismatch, margin too large…).
Works with UV Sync Selection on or off.

## Install
Build: `blender --command extension build --source-dir lowpoly_uv_tools --output-dir dist`,
then Edit > Preferences > Get Extensions > ⌄ > Install from Disk… and pick the zip.

## Tests
```
blender -b --factory-startup --python tests/run_tests.py
```
