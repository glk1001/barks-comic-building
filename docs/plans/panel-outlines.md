# Plan: non-rectangular panel outlines

> Status: **proposed 2026-12-16; nothing built.** Tick a stage off here, with its commit, as
> it lands.
>
> - [ ] Stage 1: trace outlines for pages that opt in
> - [ ] Stage 2: validate them, and notice when they are stale
> - [ ] Stage 3: show them, then switch on volume 22 page 062
> - [ ] Stage 4 (optional): volume 9 page 076
> - [ ] Stage 5 (deferred): use them in `barks-ocr`

## The problem

A panel is stored as one `[x, y, w, h]` rectangle, and Kumiko trims rectangles until they do not
overlap. That cannot describe every page.

- **Volume 22, page 062.** Panel 1 is L-shaped, with panel 2 tucked into its lower left. Panel 2's
  box starts at y=1065 when the panel starts at y=850, so "SOON!" and the rocket's nose are cut
  off. Panel 5's left edge is cut off too.
- **Volume 9, page 076.** Slanted gutters throughout. It has a `bounded/076.jpg` override, but that
  can only choose which rectangles are wrong.

A `bounded/NNN.jpg` cannot fix page 062: shrinking panel 1 to free panel 2 loses the COSMIC RAYS
barrel.

## What was found

**Kumiko already finds the shapes.** Its first step traces each panel's outer contour; later steps
reduce the contours to rectangles. Running only that step on the restored pages gave:

| Page | Outlines | Result |
|---|---|---|
| 22/062 | 5 of 5 | All correct, no override needed |
| 9/076 | 6 for 7 panels | Panels 3 and 4 are joined where "SPLAT!" crosses their gutter |

**It cannot be switched on everywhere.** Over 5,714 restored pages that have a segments file:

| | Pages |
|---|---|
| Outline count equals the stored panel count | 5,216 |
| Outline count differs | 498 |
| Count equal, but some outline fills under 85% of its box | 603 |

Those 603 are not 603 shaped pages. In a random 12 of them, about 3 had genuinely shaped panels
(8/048, 9/111, 21/024). The rest were borderless panels, title lettering, or white balloons
breaking a border. So **a matching count does not prove the outlines are right**: each page has to
be looked at.

**Numbering survives.** Sorting the outlines' boxes with `sort_panels_in_reading_order` keeps
today's order on both pages. On 9/076 (with panels 3 and 4 split by hand) it is close: panel 3 is
304 pixels below panel 1 and the tier tolerance is 299.

**Overall bounds**, which the comic build uses to place the page: identical on 22/062. On 9/076
each edge moves in by 2 or 3 pixels, so that page's built image would change slightly.

## Design

- **Opt in per page** with `bounded/NNN-outlines.json`, holding the expected count: `{"panels": 5}`.
  If the trace finds a different number, the page fails and nothing is written.
- **Segments file:** a new optional `outlines` key, one list of `[x, y]` points per panel, in the
  same order as `panels`.
- **`panels` stays `[x, y, w, h]`**, so existing readers keep working. On an opted-in page each box
  is the full rectangle around its outline, so boxes may overlap.
- **Source image:** the same one Kumiko is given, i.e. `bounded/NNN.jpg` if there is one, otherwise
  the restored page. A broken gutter is repaired by painting it back in that JPG.
- **Every other page is untouched:** no marker, no `outlines` key, same output as now.

The tracing needs OpenCV, which the reader deliberately does not ship. So the tracing lives in this
repo, and `comic-utils` gets only the constants and the pure geometry. The Kumiko checkout is third
party and is not modified.

The trace that produced the results above, for an image of size `W` x `H`:

```python
gray = cv.cvtColor(img, cv.COLOR_BGR2GRAY)
dx = cv.convertScaleAbs(cv.Sobel(gray, cv.CV_16S, 1, 0, ksize=3))
dy = cv.convertScaleAbs(cv.Sobel(gray, cv.CV_16S, 0, 1, ksize=3))
_, edges = cv.threshold(cv.addWeighted(dx, 0.5, dy, 0.5, 0), 100, 255, cv.THRESH_BINARY)
contours, _ = cv.findContours(edges, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
# Keep contours whose bounding box is over W/10 wide and H/10 high, then simplify each:
outline = cv.approxPolyDP(contour, 0.006 * cv.arcLength(contour, True), True)
```

## Stages

### Stage 1: trace

- `comic_utils/comic_consts.py`: `OUTLINES_SUFFIX = "-outlines"`.
- New `restore/panel_outlines.py` here: read the marker, trace, check the count, return outlines.
- `restore/batch_panel_bounds.py`: for an opted-in page, run Kumiko as now, then replace `panels`
  with the outlines' boxes, sort them, apply any `NNN-panel-order.json`, and carry each outline
  along with its box. Recompute `overall_bounds` unless `NNN-overall-bounds-only.jpg` exists.
- Tests on small drawn images: an L-shape, a slanted gutter, a wrong count, an order override, and
  a page with no marker giving exactly today's output.

### Stage 2: validate

- `validate_panel_segments` in `comic_utils/panel_segmentation.py`: one outline per panel, at least
  3 points each, inside the page, and each box matching its outline.
- Measure overlap between outlines when a page has them, and between boxes otherwise. Page 062's
  boxes overlap by 18% against a limit of 10%; its outlines do not cross. Use Pillow masks, as
  OpenCV is not available there.
- Staleness: a marker newer than the segments file is reported by `barks-check-build`, like the
  `NNN.jpg` override. This touches `comic_book.py`, `pages.py` and `comics_integrity.py`.
- `restore/resort_panel_segments.py`: reorder `outlines` with `panels`, or the two fall out of step.

### Stage 3: show, then switch on 22/062

- `draw_panel_bounds_on_image` draws the outline when there is one, so `just show-panel-bounds`
  becomes the visual check each page needs.
- README: document the marker next to the other `bounded/` files.
- Data: one new file, `bounded/062-outlines.json`, and one regenerated, `062.json`:

  ```bash
  just panels 22 -p 62 --force
  just show-panel-bounds 22 062
  ```

- Then rebuild the comic, because the page is now older than its segments, and sync the panel
  segments to the reader.

**Done when** panel 2 starts at about y=850, panel 1 keeps the barrel, the panel numbers and
overall bounds are unchanged, and `barks-check-build` has nothing new to say about the page.

### Stage 4 (optional): 9/076

Replace `bounded/076.jpg`, whose drawn rectangles would only trace as rectangles, with a copy of
the restored page that has the gutter painted through "SPLAT!". Add `076-outlines.json` with
`{"panels": 7}`. Keep the old JPG until the result has been checked.

### Stage 5 (deferred): `barks-ocr`

Nothing here is needed to fix the boxes. Two things would improve:

- **Crops** (`vision_prep`): blank out what lies outside the outline, so panel 1 does not show the
  top of panel 2.
- **Text to panel** (`gemini_grouper`, `vision_seed`, `ocr_check`): test against the outline. These
  take the first box that contains the text, and "SOON!" is inside panel 1's box as well as
  panel 2's. That is already so today, and the stored groups correctly say panel 2; only
  re-grouping the page would get it wrong.

## To decide

1. Is stage 3 the finish line, or are clean crops and OCR (stage 5) wanted too? Recommended: stop
   at stage 3.
2. Is 9/076 worth doing? It has no known fault beyond loose boxes. Recommended: only if stage 3
   goes well.

## Not planned

- Switching outlines on for every page, for the reason above.
- Hand-typed boxes (`NNN-panel-boxes.json`). Considered first; tracing needs no coordinates and
  describes the real shape.
