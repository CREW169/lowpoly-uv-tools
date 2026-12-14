# Low Poly UV Tools (Blender 5.0+)

A UV Editor sidebar (**N panel > Low Poly UV**) for a fast low-poly UV workflow.
Seams stay manual: mark them yourself (Edge > Mark Seam), unwrap, then use the panel.

| Step | Button | What it does |
|---|---|---|
| 1 | **Setup Material & Grid** | Creates `<Object>_UV` material with a `<Object>_ColorGrid` image (256 to 2048 px, default 512, Closest filtering), wires it to Base Color, assigns it to the selected meshes (replaces slot 1 if taken), adds a UV map if missing, and shows the grid in the UV Editor. Works in Object or Edit Mode. |
| 2 | **Straighten & Follow Quads** | Turns the *active* quad's UVs into an axis-aligned rectangle (same centre, average edge lengths, snapped to the nearest 90°), then runs Follow Active Quads on that face's whole UV island. Other islands are not touched. |
| 3 | **Copy UVs to Matching Groups** | Select the source faces (including the active face) plus one or more separate target groups with the same topology. UVs are copied corner-for-corner. **Mirror X**: targets are mirror images across local X (left/right halves). **Flip U**: flip the copied UVs horizontally. Non-matching groups are skipped with a warning. |
| 4 | **Pack into Region** | Packs the selected islands (grown to whole islands) into Full, a half, a quarter or a custom rectangle. **Margin (px)** is converted using the texture size and applies between islands and at the region edge. Rotation is only used for square regions (it would distort islands in non-square ones). **Shape**: Box (fast, default) packs by bounding boxes; Exact (slow) packs by real outlines and can take many seconds on L- or cross-shaped islands. |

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
