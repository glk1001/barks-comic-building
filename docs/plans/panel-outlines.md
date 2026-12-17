# Plan: non-rectangular panel outlines

> Status: **proposed 2026-12-16, revised the same day after review; stages 1 to 4 done, stage 5 deferred.** Tick a stage
> off here, with its commit, as it lands.
>
> - [x] Stage 1: trace outlines into an override file, and read it when bounding (reader
>   `e5e909eb`; here, the commit that ticked this)
> - [x] Stage 2: validate them, and notice when they are stale (reader `88b096db`; here, the
>   commit that ticked this)
> - [x] Stage 3: show them, then switch on volume 22 page 062 (the showing: reader `cc48af73`;
>   here, `0fa723a`. Page 062 was switched on 2026-12-16: `bounded/062-outlines.json` written,
>   `062.json` regenerated, *The Forbidium Money Bin* rebuilt and the panel segments synced to
>   the reader.)
> - [x] Stage 4 (optional): a second page (volume 9 page 076 was switched on 2026-12-16:
>   `bounded/076-outlines.json` written from a painted copy and `076.json` regenerated. The
>   result was looked at and the old `076.jpg` deleted. The painted copy is kept in the
>   volume's fixes scraps, under `images/bounded/`. *Vacation Time* was rebuilt and the panel
>   segments synced to the reader. Volume 21 page 024 was switched on the same day, as a third
>   page: see its entry under stage 4.)
> - [x] Stage 5: use them in `barks-wiki` and `barks-ocr` (started 2026-12-16: text is assigned
>   to a panel by its outline, and panel tags can be re-boxed. Reader `fd288280`; `barks-ocr`
>   `c537cbe` and `e9a5be3`, then the overhang measure and merged panels in reader `0729bb95`
>   and `barks-ocr` `e96777b`, `5be1a66`, `5a17427`. Finished 2026-12-17 with the editor's
>   frames (`barks-ocr` `f2fc348`), the wiki's crops (`barks-wiki` `e12ec272`, `0367443e`),
>   splash areas (reader `875c6aea`) and the OCR crops (`barks-ocr` `b223674`, `92184d2`).
>   Each consumer's entry below says what was done. Left over: the vision crops have not
>   been tried on a real pass.)
> - [x] After the plan: one command to switch a page on, `just outline-page` (2026-12-17; see
>   "Switching a page on" below. `barks-ocr` `179ed51` for the OCR renumbering it needed.)
> - [x] After the plan: which pages need outlines, `just outline-pages` (2026-12-17; see
>   "Which pages" below.)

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
| 22/062 | 5 of 5 | All correct, no repair needed |
| 8/048 | 8 of 8 | All correct by eye, no repair needed |
| 9/076 | 6 for 7 panels | Panels 3 and 4 are joined where "SPLAT!" crosses their gutter |
| 21/024 | 6 for 7 panels | Two panels are joined where the tree's tip crosses their gutter |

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

Page 21/024 shows how little a count says. Its trace and its stored segments both have 6 panels,
and both are wrong, in different ways: the trace joins two panels, and the stored segments have
no panel for the small inset at the bottom. (The inset was seen on a reduced overlay. Confirm it
on the full page before acting on it.)

**So what a person approves has to be what is kept.** An outline is only known to be right once
somebody has looked at it. If the bounding run traced the page afresh each time, a later
`--force` run would replace the approved outlines with whatever the page traces to that day, and
only a changed count would be noticed. The outlines are therefore written to an override file
once, checked, and read from then on. This is how `bounded/NNN.jpg` already works.

**Numbering survives.** Sorting the outlines' boxes with `sort_panels_in_reading_order` keeps
today's order on both pages. On 9/076 (with panels 3 and 4 split by hand) it is close: panel 3 is
304 pixels below panel 1 and the tier tolerance is 299.

**Overall bounds**, which the comic build uses to place the page: identical on 22/062. On 9/076
each edge moves in by 2 or 3 pixels, and on 8/048 the right edge moves in by 5, so those pages'
built images would change slightly.

**The simplifying tolerance should be a fixed number of pixels.** The first trace used 0.6% of
each outline's length, which is 17 to 32 pixels on these panels. That left the simplified outline
up to 17 pixels from the traced one on 8/048 (panels 2 and 3). A fixed 6 pixels keeps every
outline within 6, for at most two more points on a clean panel. The boxes and overall bounds
above are the same either way.

## Design

- **Opt in per page** with `bounded/NNN-outlines.json`: a JSON list with one outline per panel,
  each a list of `[x, y]` points in page pixels. The file is the source of truth.
- **A trace command writes that file.** It traces the restored page, or a painted copy given with
  `--image`, and takes the expected panel count. If the trace finds a different number, it fails
  and writes nothing. It will not overwrite an existing file without `--force`, because the file
  may have been edited by hand. `--dry-run` traces and reports without writing.
- **A joined gutter is repaired** by painting the gutter back on a copy of the page and tracing
  that, or by editing the points. The copy does not need to be kept.
- **Bounding an opted-in page does not run Kumiko.** It reads the outlines, takes each panel's box
  from its outline, sorts the boxes, applies any `NNN-panel-order.json`, and carries each outline
  along with its box. The segments file gets `size`, `numbering`, `panels`, `outlines` and
  `overall_bounds`. It has no `filename`, `gutters` or `license`; nothing in the four repos reads
  those.
- **Segments file:** a new optional `outlines` key, one list of `[x, y]` points per panel, in the
  same order as `panels`.
- **`panels` stays `[x, y, w, h]`**, so existing readers keep working. On an opted-in page each box
  is the full rectangle around its outline, so boxes may overlap.
- **A page has `NNN.jpg` or `NNN-outlines.json`, not both.** Having both is an error.
  `NNN-overall-bounds-only.jpg` now needs one or the other, where it used to need `NNN.jpg`.
- **Every other page is untouched:** no outlines file, no `outlines` key, same output as now.

A stored outline does not follow the page if the page is restored again with its art in a
different place. `NNN.jpg` has the same limit. A change of page size is caught by the existing
size check.

Only the tracing needs OpenCV, which the reader deliberately does not ship. So the trace command
lives in this repo, and everything else is plain geometry in `comic-utils`, next to the code that
already sorts and orders panels. The Kumiko checkout is third party and is not modified.

The trace, for an image of size `W` x `H`:

```python
gray = cv.cvtColor(img, cv.COLOR_BGR2GRAY)
dx = cv.convertScaleAbs(cv.Sobel(gray, cv.CV_16S, 1, 0, ksize=3))
dy = cv.convertScaleAbs(cv.Sobel(gray, cv.CV_16S, 0, 1, ksize=3))
_, edges = cv.threshold(cv.addWeighted(dx, 0.5, dy, 0.5, 0), 100, 255, cv.THRESH_BINARY)
contours, _ = cv.findContours(edges, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
# Keep contours whose bounding box is over W/10 wide and H/10 high, then simplify each:
outline = cv.approxPolyDP(contour, 6.0, True)
```

## Stages

Each bullet names its repo: **reader** is `barks-compleat-reader`, which holds `comic-utils` and
`barks-fantagraphics`; **here** is this repo.

### Stage 1: trace and read

- Reader, `comic_utils/comic_consts.py`: `OUTLINES_SUFFIX = "-outlines"`.
- Reader, `comic_utils/panel_override_files.py`: an `outlines_file` property on
  `PanelOverrideFiles`. That class already applies the one-pager rule, so a one-pager's outlines
  are found under its own volume and page.
- Reader, `comic_utils/panel_segmentation.py`: read an outlines file, and take a box from an
  outline (`x` and `y` are the smallest coordinates; `w` and `h` reach the largest, inclusive).
- Reader, `comic_utils/panel_bounding_box_processor.py`: when the page has an outlines file, build
  the segment info from it as described above. Sorting and the order override stay in
  `_get_segment_info`'s one place, and now move each outline with its box. Recompute
  `overall_bounds` unless `NNN-overall-bounds-only.jpg` exists. Update `_check_override_files`
  for the two rule changes.
- Here, new `restore/trace_panel_outlines.py` (`barks-trace-panel-outlines`) and a `justfile`
  recipe: trace, check the count, write the file.
- Tests on small drawn images: an L-shape, a slanted gutter, a wrong count, an order override,
  both override files present, and a page with no outlines file giving exactly today's output.

### Stage 2: validate

- Reader, `validate_panel_segments`: one outline per panel, at least 3 points each, inside the
  page, and each box matching its outline.
- Measure overlap between outlines when a page has them, and between boxes otherwise. Page 062's
  boxes overlap by 18% against a limit of 10%; its outlines do not cross. Use Pillow masks, as
  OpenCV is not available there.
- Staleness: an outlines file newer than the segments file is reported by `barks-check-build`,
  like the `NNN.jpg` override. This touches `comic_book.py` and `pages.py` in the reader, and
  `panel_segments_are_stale` in `comics_integrity.py` here.
- Here, `build/panel_override_checks.py`: add the new name to `_OVERRIDE_NAME`. Without this,
  `barks-check-build` reports every outlines file as "not named as any panel override is".
  Report a page that has both `NNN.jpg` and `NNN-outlines.json`, and an outlines file that is
  not a list of outlines.
- Here, `restore/resort_panel_segments.py`: reorder `outlines` with `panels`, or the two fall out
  of step.

### Stage 3: show, then switch on 22/062

- Reader, `barks_fantagraphics/panel_boxes.py`: an optional `outline` on `PanelBox`, read from the
  segments file. Every later consumer gets outlines from here.
- Reader, `draw_panel_bounds_on_image` in `barks_fantagraphics/comics_helpers.py`: draw both kinds
  of panel.
  - A panel with no outline is drawn as now: its box, with its number in the top right corner.
  - A panel with an outline gets the outline as the heavy line and its box as a thin line in
    another colour. The outline is what is being checked. The box is what every reader that
    does not know about outlines will use, so where it overlaps a neighbour should be visible.
  - The number goes inside the outline. The box's corner will not always do. On 9/076 the top
    right corner of panel 3's box is at the panel's apex, where two slanted edges meet, and a
    number drawn there would straddle the gutter.
  - `annotate` in `barks-ocr` calls the same function, so it shows outlines too.
- Here, `query/show_panel_bounds.py` (`barks-show-panel-bounds`): show both kinds, with no new
  option. It already gets its panels from `TitlePanelBoxes` and draws them with the function
  above, on both its routes: a title's pages and a one-pager's single page. A title can mix
  pages with outlines and pages without, and each page is drawn by what its segments file
  holds. Add tests for a page with outlines, a page without, and a one-pager with outlines.
  This makes `just show-panel-bounds` the visual check each page needs.
- README: document the outlines file next to the other `bounded/` files, and the trace command.
  (Done with stage 2, as the override was already being read.)
- Data: one new file, `bounded/062-outlines.json`, and one regenerated, `062.json`:

  ```bash
  just trace-outlines 22 062 --panels 5
  just panels 22 -p 62 --force
  just show-panel-bounds 22 062
  ```

- Then rebuild the comic, because the page is now older than its segments, and sync the panel
  segments to the reader.

**Done when** panel 2 starts at about y=850, panel 1 keeps the barrel, the panel numbers and
overall bounds are unchanged, and `barks-check-build` has nothing new to say about the page.
(As of 2026-12-16: panel 2 starts at y=850, the numbers and overall bounds are unchanged, and
`barks-check-build` reports only that the built comic is older than the new segments, which
the rebuild clears.)
In `barks-show-panel-bounds`, page 062 shows its five outlines with their boxes, and the pages
either side of it look exactly as they did.

### Stage 4 (optional): a second page

Two candidates. Both need a gutter repaired before they trace correctly.

- **9/076.** Paint the gutter through "SPLAT!" on a copy of the restored page and trace the copy
  with `--panels 7`. Move `bounded/076.jpg` out of the directory before bounding the page, as a
  page cannot have both, and delete it once the result has been checked. The panel count does
  not change, so the numbering holds.

  As done: the gutter was painted in its own colour between the two panels' edges from y=795
  to y=895, three pixels in from each edge. The trace then gave seven outlines and the
  validator found no fault. Panel 4's outline has 11 points because two stars leave the
  panel: one tip rises 18 pixels above its top edge near x=1424, and one reaches 25 pixels
  into the gutter near y=1000. They are what was traced and were left in. The overall bounds
  moved from `[235, 195, 2053, 2855]` to `[239, 197, 2050, 2853]`.
- **21/024.** Paint the gutter through the tree's tip and trace with `--panels 7`. If the inset
  is confirmed as a panel the stored segments lack, this page has a real fault that outlines
  fix. But the page then goes from 6 panels to 7, so panels 5 and 6 are renumbered. Anything
  that names a panel of this page by number has to be checked: the OCR groups and any wiki
  `!panel`.

  As done, 2026-12-16: the gutter was painted from x=1640 to x=1710. The trace gave seven
  outlines and the validator found no fault. The inset is the new panel 6 and the old panel 6
  is panel 7; panel 5 kept its number. What named the old numbers, and was changed to match:

  - the OCR groups, `024-easyocr-gemini-prelim-groups.json`: the inset's text to panel 6 and
    the right-hand panel's two groups to panel 7. This is what `barks-ocr`'s own rule gives
    from the new boxes, and what Gemini's `panel_id` had said all along;
  - the page capture, `024-page-capture.json`: its `panels_of_note` entry for the inset;
  - the panel tags, `024.json`: a row for the inset with no tags yet, and the old row 6
    renumbered.

  The wiki named no panel of this page. The reader's search index is built from the OCR
  groups and holds the old numbers until it is next rebuilt.

**The panel tags are a consumer this plan missed.** `barks-ocr` keeps each panel's box in
`Fantagraphics-restored-panel-tags` and refuses to load a page whose boxes differ from its
segments. Outlines change every box of a page, so switching 22/062 and 9/076 on broke the
panel-tags commands for both titles until each row's box was set to the new one. Do that
whenever a page is switched on. The scores in those rows were measured on the old crops.

### Stage 5 (deferred): the consumers

Nothing here is needed to fix the boxes. In rough order of value for effort:

- **`barks-wiki` crops** (`crop_panels` in `scripts/history_build.py`). It already crops to
  polygons typed by hand: `!panel ... outline="222,197 1290,197 ..."` for a slanted page of
  *Big-Top Bedlam*. With stored outlines it could crop to a panel's outline by default, and that
  argument would be needed only for something other than whole panels. Confirm first that the
  wiki's page images are the restored pages the outlines are measured on.

  **Done 2026-12-17**, `barks-wiki` `e12ec272` and `0367443e`. The index (`history_index.py`)
  keeps each page's outlines, and the build crops a panel to its own, draws it on the pick
  sheet and finds the panel a head is in by it. The page images are the restored pages: a
  crop by box of 9/076 panel 3 set off the build's "edge runs through ink" warning, and the
  crop by outline does not. All 99 figures were identical to the byte before and after.

  The index also had to learn about **renumbering**, which this plan had not thought of: the
  chapters name panels by number, so a page that gains a panel silently changes what a
  figure shows. Before it overwrites `pages.json` the index pairs old boxes with new and
  stops if any `!panel`, `!picture`, `+thumb` or heights row would name a different panel,
  printing what each should say. 23 pages had changed since the index of 24 October; no
  line named a renumbered panel. The wiki has a small test suite since.
- **OCR crops** (`vision_prep`): blank out what lies outside the outline, so panel 1 does not show
  the top of panel 2.

  **Done 2026-12-17**, `barks-ocr` `b223674` and `92184d2`. There turned out to be two
  kinds of crop and they want different things.

  *Panel-tag crops*, the ones Jev, the pixel score and the contact sheets see, are done: a
  panel that has an outline is cut to it, the rest paper colour, at the box's size
  (`barks_ocr.utils.panel_crops`). On 9/076, 41% of panel 3's crop had been other panels.
  Scores held for a page are of the old crops and nothing marks them stale, so both `jev`
  commands take `--page`, which with `--force` asks again about that page alone. The three
  converted pages were asked again (panel tags `7f43a3e0`): no label moved; things that
  were in the next panel fell away (9/076 panel 2, kite 0.37 to 0.04). Switching a page on
  has to include this step.

  *Vision-pass crops* (`vision_prep`, `vision_seed`) **must not be blanked**: that pass
  reads lettering, and lettering overhangs gutters. Cut to its outline, 9/076 panel 4
  loses the foot of the S of "SPLAT!". Yet as they stood, five of that page's seven crops
  showed another panel's lettering, two of them a whole balloon. So nothing is cut: what
  lies outside the outline is washed out to 30% of its own colour, and the groups the OCR
  places in the panel are kept at full strength wherever they lie. The vision-pass skill
  says that washed-out lettering is the next panel's. **Not yet tried on a real pass.**
- **Text to panel** (`gemini_grouper`, `vision_seed`, `ocr_check`): test against the outline. These
  take the first box that contains the text, and "SOON!" is inside panel 1's box today and will
  be after. The stored groups correctly say panel 2; only re-grouping the page would get it
  wrong.

  **Done 2026-12-16.** It turned out to matter more than that: the boxes round slanted panels
  overlap, so converting 9/076 put a balloon of panel 3 inside the boxes of panels 1, 3 and 4,
  and the first-box rule called it panel 1. The four places that asked (`string_replacer` was
  the fourth) now share one rule, `get_enclosing_panel` in `comic_utils.panel_segmentation`:
  the panel whose outline wholly holds the text box, or its box where it has no outline. Text
  that overhangs an outline is unplaced, as text that overhangs a box always was, and the
  fallbacks for unplaced text are unchanged. Over all 77,160 stored groups the answer changed
  for three, all on 22/062 and 9/076. `ocr_check`'s measure of how far a box overhangs its
  panel goes by the outline too, since the same day: by the box, text sitting wholly in the
  next panel measured as inside this one.
- **Panel tags** (`panel_tags` in `barks-ocr`): **done 2026-12-16.** `barks-ocr-panel-tags rebox`
  moves a page's rows onto its new boxes, pairing old boxes with new by how much they share
  (`match_panels`). It found 20 pages already out of step before any page had outlines, all
  fixed the same day: 8 whose boxes had moved, 5 renumbered, and 7 where the segmenter had cut
  a panel in two and an override had since made it whole. A leftover piece is merged into the
  whole panel's row (`find_absorbing_panels`), keeping its labels and clearing the scores.
  Renumbering a page's tags leaves `things-panels.tsv` in that repo stale until
  `barks-ocr-panel-things list` rewrites it. `barks-ocr` has had a small test suite since.
- **The editor's overlays** (`kivy_editor` in `barks-ocr`): **done 2026-12-17**, `f2fc348`. It
  framed every panel by its box, so on 9/076 the frame of panel 3 ran across panels 1 and 4
  and the number 4 was drawn inside panel 3. The frames now follow the outline. Its crop is
  still cut by the box, as a view has to be a rectangle.
- **Splash pages** (`get_panel_area_fractions` in `barks_fantagraphics/splash_pages.py`): use the
  outline's area. A box overstates a shaped panel. Neither example page is near the 0.47 line
  today.

  **Done 2026-12-17**, reader `875c6aea`. A panel that has an outline is measured by it,
  counted as a box is so the two kinds compare. On 9/076 the seven shares came to 1.25 of
  the page by box and come to 0.95 by outline. No splash page changes: the largest panel
  of the three converted pages is 0.28.

## Switching a page on

Three pages were switched on by hand, and each time something outside the segments was found
to be holding the old panels: first the panel tags, then the OCR groups and page capture,
then the Jev scores, then the wiki's figures. `just outline-page` (`restore/outline_page.py`)
is that list as one command in two steps, with the look at the trace between them. The README
has the commands and the table of what the second step runs.

What it had to have built first, in `barks-ocr`: `rebox --renumber` now renumbers a page's OCR
groups and the notes of its page capture, which on 21/024 was three groups and a note changed
by hand. A panel still on the page takes its number with it; a new panel takes the lettering
wholly inside it. Replayed on 21/024 from the commits before the hand edit, the groups file
comes out byte for byte. The capture's note is listed and not changed: it said panel 5 and
had to say 6, and nothing but its words shows that.

Not exercised on real data: the first step's writing path, and a follow-through that has
something to do. Both steps were run as dry runs on the three converted pages, which the
tags step finds in step. The first real use is the next page.

## Which pages

Three pages have outlines, and nobody knew how many should. `just outline-pages`
(`restore/outline_survey.py`) answers it by tracing every panel page the way `outline-page`
would, writing nothing to any page, and comparing each trace with the page's boxes. The
README has the commands and what the groups mean. On 2026-12-17, of 5,825 pages:

| Group | Pages | |
|---|---|---|
| A | 168 | a clean trace, and a box wrong by a tenth or more: ready to be done |
| B | 110 | a clean trace, boxes off by less |
| C | 295 | labelled irregular, a traced panel has many corners: round, or borderless |
| D | 138 | labelled irregular, the trace finds other panels than the segments |
| E, F | 657 | as D and C on pages not labelled irregular: mostly trace failures |

4,343 are rectangles the trace agrees with. So the work is in the hundreds of pages, half of
group A in volumes 8 to 10, and it is done a page at a time.

What the survey cannot tell, and a look can. In C, a round panel traced rightly from a
borderless one where the trace hugs the drawing and the box is the better answer. In D, a
page that needs a painted copy from one whose segments are wrong. `just outline-sheets` draws
the pages for that look, and `just outline-no` records a page that is to stay as boxes, so the
list is what is left to decide.

Not yet known: the panel tags of volumes 16, 23, 24, 26 and 30 have no irregular label on
any page, and volume 31 has no panel tags. That looks like volumes never reviewed for it
(16/194 has a plainly slanted gutter and no label).
If so, their irregular pages with curved panels or crossed gutters are among their E and F
rows, with nothing to tell them from trace failures.

## Painted copies

A page whose trace needs help is traced on a painted copy, and from the fourth and fifth
pages done (1/105, a shark's snout across the gutter round an inset; 1/116, a title panel
with no border) it was plain there would be many. The copy was thrown away after the trace,
which left no record of how a page's outlines were got and no way to get them again but to
paint it again. It is now kept beside the outlines as `NNN-outlines-traced.png`
(`get_traced_image_file`), written by the trace and used by it without being asked for.
`barks-check-build` knows the name. It is a png because a lossy copy need not trace to the
same outlines.

## To decide

1. Is stage 3 the finish line, or are the consumers (stage 5) wanted too? Recommended: stop at
   stage 3, and take the wiki crops first if any of stage 5 is done.
2. Is a second page worth doing? 9/076 has no known fault beyond loose boxes. 21/024 may have a
   real one, at the cost of renumbering. Recommended: only if stage 3 goes well, and 21/024
   first if its inset is confirmed.

## Not planned

- Switching outlines on for every page, for the reason above.
- Tracing afresh on every bounding run, with only a count in the override file. This was the
  first design. It would let an unchecked trace replace a checked one.
- Hand-typed boxes (`NNN-panel-boxes.json`). Considered first; tracing needs no coordinates and
  describes the real shape.
