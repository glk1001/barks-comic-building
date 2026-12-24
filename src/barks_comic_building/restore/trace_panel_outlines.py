"""Trace a page's panel outlines into its `NNN-outlines.json` override.

A panel is normally one rectangle, which cannot describe an L-shaped panel or a slanted
gutter. A page with an outlines override keeps each panel's real shape instead, and
`barks-batch-panel-bounds` reads the override in place of running Kumiko.

This command only makes the override. The outlines it writes are a trace, and a trace is
not known to be right until somebody has looked at it - a balloon that breaks a border or
a drawing that crosses a gutter gives the right number of wrong outlines often enough. So
the file is written once, checked with `barks-show-panel-bounds`, and read from then on:
bounding the page again uses what was checked, not a fresh trace.

A page whose trace needs help is traced on a painted copy of it, given with `--image`:
the page with a gutter painted back where a drawing crosses it, or a frame drawn round a
panel that has none. That copy is the only record of how the outlines were got, and the
only way to get them again, so it is kept beside them as `NNN-outlines-traced.png` and
used without being asked for whenever the page is traced again.

The trace is the first step of Kumiko's own: the outer contour of everything the page's
edges enclose. Kumiko goes on to reduce those contours to rectangles, and this does not.
"""

import sys
from pathlib import Path
from typing import NamedTuple

import cv2 as cv
import numpy as np
import typer
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE
from barks_fantagraphics.comic_book import get_page_str
from barks_fantagraphics.comics_database import ComicsDatabase
from barks_fantagraphics.comics_utils import get_abbrev_path
from comic_utils.comic_consts import OUTLINES_SUFFIX, PNG_FILE_EXT
from comic_utils.common_typer_options import LogLevelArg
from comic_utils.panel_override_files import PanelOverrideFiles
from comic_utils.panel_segmentation import (
    MIN_OUTLINE_POINTS,
    get_outline_box,
    order_panel_outlines,
)
from comic_utils.pil_image_utils import load_pil_image_for_reading
from loguru import logger
from PIL.Image import Image as PilImage

from barks_comic_building.cli_setup import get_comic_titles, init_logging
from barks_comic_building.restore.batch_panel_bounds import (
    get_titles_to_process,
    one_pagers_on_pages,
)

APP_LOGGING_NAME = "tout"

# Kumiko's own: an edge is where the brightness changes by more than this.
EDGE_THRESHOLD = 100

# A shape narrower or shorter than this fraction of the page is lettering or a stray
# mark, not a panel. Kumiko's own.
MIN_PANEL_FRACTION = 0.1

# How far the kept outline may stray from the traced one, in pixels. A fixed distance
# rather than Kumiko's fraction of the outline's length: that fraction is 17 to 32 pixels
# on a Barks panel, and cut 17 off the slanted panels of volume 8 page 048. At 6, a
# straight-edged panel still comes out as its corners and nothing else.
OUTLINE_TOLERANCE_PX = 6.0

# What follows a page's number in the name of the painted copy its outlines were traced on.
TRACED_IMAGE_ENDING = OUTLINES_SUFFIX + "-traced" + PNG_FILE_EXT

Outline = list[list[int]]


class OutlinesNotWrittenError(Exception):
    """The outlines override was not written, and the message says why."""


def trace_panel_outlines(image: PilImage) -> list[Outline]:
    """Return the outline of each panel-sized shape on a page, in reading order.

    Args:
        image: The page, or a copy of it with a gutter painted back in.

    Returns:
        One list of `[x, y]` points per shape, in page pixels.

    """
    width, height = image.size
    gray = cv.cvtColor(np.asarray(image.convert("RGB")), cv.COLOR_RGB2GRAY)
    grad_x = cv.convertScaleAbs(cv.Sobel(gray, cv.CV_16S, 1, 0, ksize=3))
    grad_y = cv.convertScaleAbs(cv.Sobel(gray, cv.CV_16S, 0, 1, ksize=3))
    _, edges = cv.threshold(
        cv.addWeighted(grad_x, 0.5, grad_y, 0.5, 0), EDGE_THRESHOLD, 255, cv.THRESH_BINARY
    )
    contours, _ = cv.findContours(edges, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)

    outlines: list[Outline] = []
    for contour in contours:
        _x, _y, w, h = cv.boundingRect(contour)
        if w <= width * MIN_PANEL_FRACTION or h <= height * MIN_PANEL_FRACTION:
            continue
        outline = cv.approxPolyDP(contour, OUTLINE_TOLERANCE_PX, closed=True)
        if len(outline) >= MIN_OUTLINE_POINTS:
            outlines.append([[int(x), int(y)] for x, y in outline.reshape(-1, 2)])

    _panels, ordered = order_panel_outlines(outlines)

    return ordered


def format_outlines(outlines: list[Outline]) -> str:
    """Return the outlines as the override file's text: JSON, with one panel to a line.

    Args:
        outlines: One list of `[x, y]` points per panel.

    Returns:
        The file's contents. A line per panel, so that a point can be found and edited.

    """
    lines = ["    [" + ", ".join(f"[{x}, {y}]" for x, y in outline) + "]" for outline in outlines]

    return "[\n" + ",\n".join(lines) + "\n]\n"


def _describe(outlines: list[Outline]) -> str:
    """Return a line per outline: its number, how many points it has, and its box."""
    return "\n".join(
        f"    {num}: {len(outline)} points, box {get_outline_box(outline)}"
        for num, outline in enumerate(outlines, start=1)
    )


def get_traced_image_file(override_files: PanelOverrideFiles) -> Path:
    """Return where the painted copy a page's outlines were traced on is kept.

    Args:
        override_files: Where the page's overrides go.

    Returns:
        The "NNN-outlines-traced.png" beside the page's outlines, which need not exist.

    """
    return override_files.bounded_dir / (override_files.page_str + TRACED_IMAGE_ENDING)


def _load_page_to_trace(srce_file: Path, image_file: Path | None) -> PilImage:
    """Return the image to trace: the page, or the copy of it given in its place."""
    if srce_file.is_symlink():
        msg = (
            f'The page is linked from another volume: "{get_abbrev_path(srce_file)}".'
            f" Trace it in the volume it lives in."
        )
        raise OutlinesNotWrittenError(msg)
    if not srce_file.is_file():
        msg = f'Could not find the page: "{srce_file}".'
        raise OutlinesNotWrittenError(msg)

    page = load_pil_image_for_reading(srce_file)
    if image_file is None:
        return page

    if not image_file.is_file():
        msg = f'Could not find the image to trace: "{image_file}".'
        raise OutlinesNotWrittenError(msg)
    image = load_pil_image_for_reading(image_file)
    if image.size != page.size:
        msg = (
            f'The image to trace, "{image_file}", is {image.size[0]}x{image.size[1]}'
            f" and the page is {page.size[0]}x{page.size[1]}."
            f" Its outlines would be in the wrong place."
        )
        raise OutlinesNotWrittenError(msg)

    return image


def write_page_outlines(  # noqa: PLR0913
    srce_file: Path,
    override_files: PanelOverrideFiles,
    *,
    expected_panels: int,
    image_file: Path | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> list[Outline]:
    """Trace a page and write its outlines override.

    Args:
        srce_file: The page.
        override_files: Where the page's overrides go.
        expected_panels: How many panels the page has. A trace that finds another number
            has joined two panels or split one, and is not written.
        image_file: A copy of the page to trace in its place, the same size: the page
            with a gutter painted back where a drawing crosses it. It is kept beside
            the outlines when they are written. With none given, the copy kept from the
            page's last trace is used, if there is one.
        force: Replace an outlines override that is already there.
        dry_run: Trace and report, but write nothing.

    Returns:
        The outlines, in reading order.

    Raises:
        OutlinesNotWrittenError: The page or the image is not there or is the wrong size,
            the trace found the wrong number of panels, or there is already an override
            and `force` was not given.

    """
    outlines_file = override_files.outlines_file
    kept_file = get_traced_image_file(override_files)

    # A page that needed a painted copy once needs it every time: traced bare it gives
    # the outlines that were wrong before, with the right number of them often enough.
    is_kept = kept_file.is_file() and (
        image_file is None or image_file.resolve() == kept_file.resolve()
    )
    if is_kept:
        image_file = kept_file

    image = _load_page_to_trace(srce_file, image_file)
    outlines = trace_panel_outlines(image)

    if len(outlines) != expected_panels:
        hint = (
            "Fewer usually means a drawing crosses a gutter and joins two panels: paint"
            " the gutter back on a copy of the page and trace that with --image."
            if len(outlines) < expected_panels
            else "More usually means a border is broken, or something that is not a panel"
            " is as big as one: paint over it on a copy of the page and trace that with"
            " --image."
        )
        msg = (
            f"Found {len(outlines)} outlines where {expected_panels} panels were expected,"
            f' so nothing was written for "{get_abbrev_path(srce_file)}":\n'
            f"{_describe(outlines)}\n{hint}"
        )
        raise OutlinesNotWrittenError(msg)

    # Say which image was traced. With a painted copy it is not the page, and the copy is
    # the thing to look at if the outlines are wrong.
    if image_file is None:
        traced = f'on "{get_abbrev_path(srce_file)}"'
    elif is_kept:
        traced = (
            f'for "{get_abbrev_path(srce_file)}" on the copy kept from its last trace,'
            f' "{image_file}"'
        )
    else:
        traced = f'for "{get_abbrev_path(srce_file)}" on the copy "{image_file}"'
    logger.info(f"Traced {len(outlines)} outlines {traced}:\n{_describe(outlines)}")

    keeps_copy = image_file is not None and not is_kept
    if dry_run:
        logger.info(f'Dry run: would write "{outlines_file}":\n{format_outlines(outlines)}')
        if keeps_copy:
            logger.info(f'Dry run: would keep the copy that was traced as "{kept_file}".')
        return outlines

    if outlines_file.is_file() and not force:
        msg = (
            f'There is already an outlines override, "{outlines_file}", and it may have'
            f" been edited by hand. Use --force to replace it."
        )
        raise OutlinesNotWrittenError(msg)

    outlines_file.parent.mkdir(exist_ok=True)
    outlines_file.write_text(format_outlines(outlines))
    logger.success(f'Wrote "{outlines_file}".')

    if keeps_copy:
        # As a png: a lossy copy would not trace to these outlines again.
        image.convert("RGB").save(kept_file)
        logger.success(f'Kept the copy that was traced as "{kept_file}".')

    if override_files.bounds_file.is_file():
        logger.warning(
            f'The page also has a bounds override, "{override_files.bounds_file}". A page'
            f" cannot have both: move that file out of the directory before bounding the"
            f" page."
        )

    return outlines


class PageFiles(NamedTuple):
    """Where a volume page's files are."""

    srce_file: Path
    override_files: PanelOverrideFiles
    # Under the collection's volume and page for a one-pager only ever restored there.
    segments_file: Path


def find_page(
    comics_database: ComicsDatabase, titles: list[str], volume: int, page_str: str
) -> PageFiles:
    """Return a volume page's image, its panel segments and where its overrides go.

    Found the way `barks-batch-panel-bounds` finds it, so that the outlines are traced on
    the image that command would have given Kumiko, and are written where it will look.

    Args:
        comics_database: The comics database.
        titles: The volume's titles, and its one-pagers on this page.
        volume: The Fantagraphics volume.
        page_str: The page's number in the volume, zero-padded.

    Returns:
        The page's image, its override files and its segments file.

    Raises:
        typer.BadParameter: The page is not a panel page of the volume.

    """
    pages = {
        srce_file: PageFiles(
            srce_file,
            comics_database.get_panel_override_files(title_pages.volume, int(dest_file.stem)),
            dest_file,
        )
        for title_pages in get_titles_to_process(comics_database, titles, {page_str})
        for srce_file, dest_file in title_pages.page_pairs
    }
    if len(pages) != 1:
        # A one-pager that a story of its volume also owns is found twice, as one file.
        msg = f"Volume {volume} page {page_str} is {len(pages)} pages: {sorted(pages)}."
        raise typer.BadParameter(msg)

    return next(iter(pages.values()))


app = typer.Typer()


@app.command(help="Trace a page's panel outlines into its outlines override")
def main(  # noqa: PLR0913
    volume: int = typer.Option(..., "--volume", "-v", help="Fanta volume."),
    fanta_page: int = typer.Option(..., "--fanta-page", "-p", help="Fanta volume page.", min=1),
    panels: int = typer.Option(
        ...,
        "--panels",
        "-n",
        min=1,
        help="How many panels the page has. A trace that finds another number is not written.",
    ),
    image_file: Path | None = typer.Option(  # noqa: B008
        None,
        "--image",
        help="A copy of the page to trace in its place, the same size, with a gutter"
        " painted back where a drawing crosses it. It is kept beside the outlines, and"
        " used again without being given.",
    ),
    force: bool = typer.Option(
        default=False, help="Replace an outlines override that is already there."
    ),
    dry_run: bool = typer.Option(default=False, help="Trace and report, but write nothing."),
    log_level_str: LogLevelArg = "DEBUG",
) -> None:
    init_logging(APP_LOGGING_NAME, "barks-cmds.log", log_level_str)

    page_str = get_page_str(fanta_page)
    comics_database, titles = get_comic_titles(str(volume), "")
    titles += [ENUM_TO_STR_TITLE[title] for title in one_pagers_on_pages([volume], {page_str})]
    srce_file, override_files, _ = find_page(comics_database, titles, volume, page_str)

    try:
        write_page_outlines(
            srce_file,
            override_files,
            expected_panels=panels,
            image_file=image_file,
            force=force,
            dry_run=dry_run,
        )
    except OutlinesNotWrittenError as e:
        logger.error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    app()
