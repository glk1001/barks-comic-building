"""Checks that each hand-made panel override is read, and is of the page it is filed under.

An override is a file somebody puts in a volume's `bounded/` directory under a page number
they typed, and both ways of getting that number wrong are silent. Under a page nothing
reads, it does nothing, which looks like a segmenter that ignored it. Under another page it
is used, and that page gets panels drawn for a different picture: `Collection Day` was one
panel the size of the page because its override was a drawing of `Art Appreciation`.

An outlines override has two more ways to be wrong, and both stop its page being bounded
at all, which is not noticed until somebody next bounds it: it can be something other
than a list of outlines, and it can sit beside a bounds override of the same page.

The painted copy a page's outlines were traced on is kept beside them. It is read only
when the page is traced again, so one with no outlines beside it is kept for nothing.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

from barks_fantagraphics.comic_book import get_page_str
from barks_fantagraphics.comic_book_info import get_panel_override_home
from comic_utils.comic_consts import (
    JPG_FILE_EXT,
    JSON_FILE_EXT,
    OUTLINES_SUFFIX,
    OVERALL_BOUNDS_ONLY_SUFFIX,
    PANEL_ORDER_SUFFIX,
)
from comic_utils.panel_segmentation import read_panel_outlines

from barks_comic_building.restore.image_checks import (
    get_check_thumbnail,
    get_thumbnail_correlation,
)
from barks_comic_building.restore.trace_panel_outlines import TRACED_IMAGE_ENDING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from PIL import Image

_OVERRIDE_NAME = re.compile(
    r"(?P<page>\d{3})(?:"
    + "|".join(
        re.escape(ending)
        for ending in (
            JPG_FILE_EXT,
            OVERALL_BOUNDS_ONLY_SUFFIX + JPG_FILE_EXT,
            PANEL_ORDER_SUFFIX + JSON_FILE_EXT,
            OUTLINES_SUFFIX + JSON_FILE_EXT,
            TRACED_IMAGE_ENDING,
        )
    )
    + ")"
)

# How much better an override has to match another page than its own before it is reported.
# An override can be painted over until it is hardly its own page any more, so a poor match
# alone says nothing. Of the 365 in the library on 2026-12-16, 350 matched their own page at
# 0.9 or better. The most heavily redrawn matched theirs at 0.39 to 0.8, and no other page of
# the volume by more than 0.01 better. The one wrong page was 0.41 against 0.82.
MIN_OTHER_PAGE_MARGIN = 0.2


@dataclass(frozen=True, slots=True)
class OverrideFinding:
    """One override that is wrong, and what to do about it."""

    file: Path
    fault: str
    advice: str


def get_override_page(file: Path) -> str | None:
    """Return the page number an override's name gives, or None if no tool reads that name."""
    match = _OVERRIDE_NAME.fullmatch(file.name)
    return match["page"] if match else None


def find_unread_overrides(
    volume: int, files: list[Path], read_pages: frozenset[str]
) -> list[OverrideFinding]:
    """Return the overrides that nothing reads.

    Args:
        volume: The Fantagraphics volume the files are in.
        files: The contents of the volume's `bounded/` directory.
        read_pages: The volume's pages that are segmented: its titles' restorable pages,
            and its one-pagers, wherever those were restored.

    Returns:
        A finding for each, in the order given.

    """
    findings: list[OverrideFinding] = []
    for file in files:
        page = get_override_page(file)
        if page is None:
            findings.append(
                OverrideFinding(
                    file,
                    "is not named as any panel override is",
                    f'Name it "NNN{JPG_FILE_EXT}", "NNN{OVERALL_BOUNDS_ONLY_SUFFIX}{JPG_FILE_EXT}",'
                    f' "NNN{PANEL_ORDER_SUFFIX}{JSON_FILE_EXT}",'
                    f' "NNN{OUTLINES_SUFFIX}{JSON_FILE_EXT}" or "NNN{TRACED_IMAGE_ENDING}".',
                )
            )
            continue

        # Before the read pages: the collection's pages are its title's, so they are
        # among those, but their overrides are read from the one-pagers' own volumes.
        home_volume, home_page = get_panel_override_home(volume, int(page))
        if (home_volume, home_page) != (volume, int(page)):
            findings.append(
                OverrideFinding(
                    file,
                    "is never read: it is filed under a one-pager's collection page number",
                    f"If it is of that one-pager, move it to volume {home_volume}'s"
                    f' directory as "{get_page_str(home_page)}{file.name[len(page) :]}".',
                )
            )
        elif page not in read_pages:
            findings.append(
                OverrideFinding(
                    file,
                    f"is never read: page {page} is not a panel page of any title",
                    "Check the page number.",
                )
            )

    return findings


def find_bad_outlines(files: list[Path]) -> list[OverrideFinding]:
    """Return the outlines overrides that would stop their page being bounded.

    Args:
        files: The contents of a volume's `bounded/` directory.

    Returns:
        A finding for each outlines override that is not a list of outlines, for each
        that has a bounds override of the same page beside it, and for each painted
        copy that has no outlines beside it, in the order given.

    """
    outlines_ending = OUTLINES_SUFFIX + JSON_FILE_EXT
    names = {file.name for file in files}

    findings: list[OverrideFinding] = []
    for file in files:
        page = get_override_page(file)
        if page is not None and file.name.endswith(TRACED_IMAGE_ENDING):
            if page + outlines_ending not in names:
                findings.append(
                    OverrideFinding(
                        file,
                        "is the copy a page's outlines were traced on, and the page has"
                        " no outlines",
                        "Trace the page with barks-outline-page, which uses it, or move"
                        " it out of the directory.",
                    )
                )
            continue
        if page is None or not file.name.endswith(outlines_ending):
            continue

        try:
            read_panel_outlines(file)
        except (OSError, ValueError) as e:
            findings.append(
                OverrideFinding(
                    file,
                    f"cannot be read as a list of outlines: {e}",
                    "Fix its points, or trace the page again with"
                    " barks-trace-panel-outlines --force.",
                )
            )

        bounds_name = page + JPG_FILE_EXT
        if bounds_name in names:
            findings.append(
                OverrideFinding(
                    file,
                    f'has a bounds override, "{bounds_name}", beside it: a page\'s panels'
                    f" come from one or the other, and with both it is not bounded at all",
                    "Move the one that is not wanted out of the directory, then re-run"
                    " barks-batch-panel-bounds for the page.",
                )
            )

    return findings


def _thumbnails(files: Iterable[Path]) -> dict[Path, Image.Image | Exception]:
    """Return each image's thumbnail, or why it could not be read. Decoding is the slow part."""

    def thumbnail(file: Path) -> Image.Image | Exception:
        try:
            return get_check_thumbnail(file, fast=True)
        except (OSError, SyntaxError) as e:
            return e

    to_read = list(files)
    with ThreadPoolExecutor() as executor:
        return dict(zip(to_read, executor.map(thumbnail, to_read), strict=True))


def find_overrides_of_another_page(
    files: list[Path], scans: Mapping[str, Path]
) -> list[OverrideFinding]:
    """Return the override images that look more like another page than like their own.

    Only an override that is a poor match for its own page is compared with the rest of
    the volume.

    Args:
        files: The contents of a volume's `bounded/` directory.
        scans: The volume's scans by page number.

    Returns:
        A finding for each, in the order given.

    """
    pages = {
        file: page
        for file in files
        if file.suffix == JPG_FILE_EXT and (page := get_override_page(file)) in scans and page
    }
    thumbnails = _thumbnails([*pages, *{scans[page] for page in pages.values()}])

    def correlation(override: Image.Image, page: str) -> float:
        scan = thumbnails[scans[page]]
        # An unreadable scan is for the checks on the scans to report.
        return 0.0 if isinstance(scan, Exception) else get_thumbnail_correlation(override, scan)

    findings: list[OverrideFinding] = []
    for file, page in pages.items():
        override = thumbnails[file]
        if isinstance(override, Exception):
            findings.append(OverrideFinding(file, f"cannot be read: {override}", "Replace it."))
            continue

        own = correlation(override, page)
        if own > 1 - MIN_OTHER_PAGE_MARGIN:
            continue  # No page can match it better by the margin.

        thumbnails |= _thumbnails(scan for scan in scans.values() if scan not in thumbnails)
        best_page = max(scans, key=lambda other: correlation(override, other))
        best = correlation(override, best_page)
        if best - own >= MIN_OTHER_PAGE_MARGIN:
            findings.append(
                OverrideFinding(
                    file,
                    f"looks like page {best_page} ({best:.2f}), not page {page} ({own:.2f})",
                    "Check it was drawn on the right page, then re-run"
                    " barks-batch-panel-bounds for the pages it changes.",
                )
            )

    return findings
