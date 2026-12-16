"""Re-order existing panel segments files into our reading order, without re-running kumiko.

`barks-batch-panel-bounds` sorts the panels it gets from kumiko before saving. Files made
before that existed hold kumiko's order, which reads jogged tiers column-wise. The panel
index is the public panel number, so those files are silently mis-numbered until they are
re-sorted - and once re-sorted, everything that named a panel on that page (the censorship
CSV, the OCR groups, the search index) must be re-pointed. So this is a one-off migration
tool with a dry run that lists exactly which pages would change.
"""

import json
from pathlib import Path
from typing import Any

import typer
from barks_fantagraphics.comics_consts import RESTORABLE_PAGE_TYPES
from barks_fantagraphics.comics_database import ComicsDatabase
from barks_fantagraphics.comics_utils import get_abbrev_path
from comic_utils.common_typer_options import LogLevelArg, TitleArg, VolumesArg
from comic_utils.panel_bounding_box_processor import BoundingBoxProcessor
from comic_utils.panel_override_files import PanelOverrideFiles
from comic_utils.panel_segmentation import get_min_max_panel_values, get_panel_order
from loguru import logger

from barks_comic_building.cli_setup import get_comic_titles, init_logging

APP_LOGGING_NAME = "rsrt"


def get_resorted_segment_info(
    segment_info: dict[str, Any], override_files: PanelOverrideFiles
) -> tuple[dict[str, Any], list[int]] | None:
    """Return the segments in reading order and the new order, or None if already in order.

    Args:
        segment_info: The parsed segments json.
        override_files: Where the page's order or bounds overrides are, if it has any.

    Returns:
        ``(new segment info, order)`` where ``order[i]`` is the old 1-based number of the
        panel now at position ``i``; or None when nothing would move. A page's outlines,
        if it has them, are moved with its panels.

    """
    panels = [list(p) for p in segment_info["panels"]]
    order_override = BoundingBoxProcessor.get_panel_order_override(override_files)
    positions = get_panel_order(panels, order_override)
    sorted_panels = [panels[i] for i in positions]

    # By the boxes and not the positions: two panels with the same box - either side of a
    # slanted gutter - cannot be told apart by it, so a page whose boxes are in order is
    # in order as far as anyone here can say.
    if sorted_panels == panels:
        return None

    new_info = {**segment_info, "panels": sorted_panels}

    # Outlines that do not pair off with the panels are left for the validator to report.
    outlines = segment_info.get("outlines")
    if isinstance(outlines, list) and len(outlines) == len(panels):
        new_info["outlines"] = [outlines[i] for i in positions]

    if not override_files.overall_bounds_file.is_file():
        new_info["overall_bounds"] = list(get_min_max_panel_values(new_info))

    return new_info, [i + 1 for i in positions]


def resort_segments_file(
    segments_file: Path, override_files: PanelOverrideFiles, *, dry_run: bool
) -> bool:
    """Re-sort one segments file in place. Returns whether its order changed (or would).

    Args:
        segments_file: The segments json.
        override_files: Where the page's overrides are, if it has any.
        dry_run: Report only; leave the file alone.

    Returns:
        True when the panel order differed from reading order.

    """
    if segments_file.is_symlink():
        logger.info(f'Linked from another volume - skipping "{get_abbrev_path(segments_file)}".')
        return False
    if not segments_file.is_file():
        logger.warning(f'No segments file "{get_abbrev_path(segments_file)}" - skipping.')
        return False

    with segments_file.open() as f:
        segment_info = json.load(f)

    resorted = get_resorted_segment_info(segment_info, override_files)
    if resorted is None:
        return False

    new_info, order = resorted
    verb = "Would re-order" if dry_run else "Re-ordered"
    logger.warning(f'{verb} "{get_abbrev_path(segments_file)}": new order {order}.')

    if not dry_run:
        BoundingBoxProcessor.save_panels_segment_info(segments_file, new_info)

    return True


def resort_panel_segments(
    comics_database: ComicsDatabase, title_list: list[str], *, dry_run: bool
) -> int:
    """Re-sort every restorable page's segments file for each title.

    Args:
        comics_database: The comics database.
        title_list: The titles to process.
        dry_run: Report only.

    Returns:
        The number of pages whose order changed (or would).

    """
    num_changed = 0
    for title in title_list:
        logger.info(f'Checking panel order for all pages in "{title}"...')
        comic = comics_database.get_comic_book(title)

        for segments_file in comic.get_srce_panel_segments_files(RESTORABLE_PAGE_TYPES):
            override_files = comic.get_panel_override_files(int(segments_file.stem))
            if resort_segments_file(segments_file, override_files, dry_run=dry_run):
                num_changed += 1

    verb = "would change" if dry_run else "changed"
    logger.info(f"Panel order {verb} on {num_changed} pages.")
    return num_changed


app = typer.Typer()


@app.command(help="Re-order existing panel segments files into reading order (no kumiko run)")
def main(
    volumes_str: VolumesArg = "",
    title_str: TitleArg = "",
    dry_run: bool = typer.Option(
        default=False, help="List the pages whose panel order would change; write nothing."
    ),
    log_level_str: LogLevelArg = "INFO",
) -> None:
    init_logging(APP_LOGGING_NAME, "resort-panel-segments.log", log_level_str)

    comics_database, titles = get_comic_titles(volumes_str, title_str)

    resort_panel_segments(comics_database, titles, dry_run=dry_run)


if __name__ == "__main__":
    app()
