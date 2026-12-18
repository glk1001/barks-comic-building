# ruff: noqa: T201
"""List the pages whose panels are not their boxes, and draw them to be looked at.

A page is given outlines one at a time, with `barks-outline-page`. This is how to know
which pages to give them to. It traces every panel page of the library the way that
command would, writes nothing to any page, and compares each trace with the boxes the
page's segments hold now.

`pages` writes the list, twice, beside the panel tags: `outline-pages.tsv` with the worst
page first, and `outline-pages-by-volume.tsv` with the same rows in volume and page
order. A page is on it if the trace and the boxes disagree, and is put in a group by how:

- A: the trace is clean, and some box is wrong by a tenth or more. Ready to be done.
- B: the trace is clean, and the boxes are a little off.
- C: the page is labelled irregular, and a traced panel has many corners. A round panel
  traced rightly, or a borderless one where the trace hugs the drawing and the box is
  the better answer. Only a look says which.
- D: the page is labelled irregular, and the trace finds other panels than the segments
  hold. A drawing crosses a gutter or a border is broken, and the page needs a painted
  copy to trace; or the segments are what is wrong.
- E, F: as D and C, for a page not labelled irregular. Mostly a trace gone wrong on a
  page of plain rectangles, where art touches a border or a title logo is a panel.

"Labelled irregular" is the `irregular_panels` label `barks-ocr` keeps in a page's panel
tags, read here and never written. A volume nobody has reviewed for it has no labels, and
its irregular pages are then in E and F with nothing to tell them from the rest.

A page leaves the list when it is given outlines, as `barks-outline-page` takes it off when it
writes them, or when `no` records that it is to stay as boxes, in `outline-pages-no.tsv`. A
survey leaves both out. So the list is what is left to decide.

`sheets` draws the listed pages a volume at a time, under the panel tags' `sheets/`:
each page with its trace in red over its boxes in blue, captioned with its group and its
place in the list. It draws groups A to D unless told otherwise.
"""

import csv
import json
from collections import Counter
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE
from barks_fantagraphics.comic_book import get_page_str
from barks_fantagraphics.comic_book_info import (
    NON_COMIC_TITLES,
    ONE_PAGER_COLLECTION_VOLUME,
    get_located_one_pagers,
    get_one_pager_collection_slot,
    get_one_pager_fanta_vol_and_page,
)
from barks_fantagraphics.comics_database import ComicsDatabase
from barks_fantagraphics.fanta_comics_info import FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER
from comic_utils.common_typer_options import LogLevelArg
from comic_utils.panel_segmentation import (
    RawOutline,
    RawPanel,
    get_outline_box,
    get_outline_pixel_area,
    get_panel_outlines,
    get_rect_area_in_outline,
    match_panels,
)
from comic_utils.pil_image_utils import load_pil_image_for_reading
from intspan import intspan
from PIL import Image, ImageDraw, ImageFont
from PIL.Image import Image as PilImage

from barks_comic_building.cli_setup import get_comic_titles, init_logging
from barks_comic_building.restore.batch_panel_bounds import (
    TitlePages,
    get_titles_to_process,
    one_pager_job,
)
from barks_comic_building.restore.trace_panel_outlines import trace_panel_outlines

APP_LOGGING_NAME = "scan"

PANEL_TAGS_DIRNAME = "Fantagraphics-restored-panel-tags"
RANKED_LIST_FILE = "outline-pages.tsv"
BY_VOLUME_LIST_FILE = "outline-pages-by-volume.tsv"
NO_FILE = "outline-pages-no.tsv"
SHEETS_SUBDIR = Path("sheets") / "outlines"

# A box is wrong by the larger of two shares: how much of the panel it leaves out, and
# how much of the box is not the panel.
BOX_WRONG = 0.10
BOX_A_LITTLE_OFF = 0.03
# A traced panel that fills less of the box round it than this is not a rectangle.
RECTANGLE_FILL = 0.95
# A trace of straight sides has few corners: a slanted gutter makes four of them and an
# L-shaped panel six. One with more than this follows a curve, or a drawing.
MAX_CLEAN_CORNERS = 12
# The `frameless` share at which `barks-ocr` calls a page's panels borderless.
BORDERLESS_MIN = 0.10

GROUPS = {
    "A": "clean trace, a box wrong by a tenth or more",
    "B": "clean trace, boxes a little off",
    "C": "labelled irregular; a traced panel has many corners (curved, or borderless)",
    "D": "labelled irregular; the trace finds other panels than the segments",
    "E": "not labelled irregular; the trace finds other panels than the segments",
    "F": "not labelled irregular; a traced panel has many corners (usually art over a border)",
}
DEFAULT_SHEET_GROUPS = "ABCD"

LIST_COLUMNS = (
    "rank",
    "group",
    "volume",
    "page",
    "title",
    "panels",
    "traced",
    "worst_pct",
    "worst_panel",
    "most_corners",
    "labelled_irregular",
    "borderless",
    "what",
)
NO_COLUMNS = ("volume", "page", "note")

DEFAULT_WORKERS = 8
# As `barks-ocr` draws its sheets of whole pages: 3 across, 18 to a sheet.
SHEET_COLS = 3
PAGES_PER_SHEET = 18
THUMB_SIZE = (660, 940)
CAPTION_HEIGHT = 34
CAPTION_FONT_SIZE = 22
BOX_COLOUR = (0, 90, 255)
TRACE_COLOUR = (255, 0, 0)
BOX_LINE_WIDTH = 7
TRACE_LINE_WIDTH = 11

PageKey = tuple[int, str]


@dataclass(frozen=True)
class PageMeasure:
    """How a page's trace compares with the boxes its segments hold.

    Attributes:
        panels: How many panels the segments hold.
        traced: How many the trace found.
        is_paired: True if every traced panel is one of the segments' panels, so that the
            two can be compared panel by panel.
        worst: The largest share by which a box is wrong, 0.0 to 1.0. 0.0 if not paired.
        worst_panel: The number of the panel whose box that is. 0 if there is none.
        min_fill: The least share of the box round it that a traced panel fills.
        most_corners: The most points a traced panel has.

    """

    panels: int
    traced: int
    is_paired: bool
    worst: float = 0.0
    worst_panel: int = 0
    min_fill: float = 1.0
    most_corners: int = 0


def measure_page(boxes: Sequence[RawPanel], outlines: Sequence[RawOutline]) -> PageMeasure:
    """Compare a page's trace with its boxes.

    Args:
        boxes: The page's panels as its segments hold them, each ``[x, y, w, h]``.
        outlines: The outlines a trace of the page found.

    Returns:
        The comparison.

    """
    fills = []
    for outline in outlines:
        _x, _y, width, height = get_outline_box(outline)
        fills.append(get_outline_pixel_area(outline) / (width * height))
    min_fill = min(fills, default=1.0)
    most_corners = max((len(outline) for outline in outlines), default=0)

    def unpaired() -> PageMeasure:
        return PageMeasure(
            len(boxes),
            len(outlines),
            is_paired=False,
            min_fill=min_fill,
            most_corners=most_corners,
        )

    if len(outlines) != len(boxes):
        return unpaired()
    match = match_panels(boxes, [get_outline_box(outline) for outline in outlines])
    if any(old_at is None for old_at in match.old_for_new):
        return unpaired()

    worst, worst_panel = 0.0, 0
    for outline, old_at in zip(outlines, match.old_for_new, strict=True):
        assert old_at is not None  # Checked just above; said again for the type checkers.
        x, y, width, height = boxes[old_at]
        outline_area = get_outline_pixel_area(outline)
        shared = get_rect_area_in_outline((x, y, x + width, y + height), outline)
        left_out = 1 - shared / outline_area if outline_area else 0.0
        not_the_panel = 1 - shared / (width * height) if width * height else 0.0
        if max(left_out, not_the_panel) > worst:
            worst, worst_panel = max(left_out, not_the_panel), old_at + 1

    return PageMeasure(
        len(boxes),
        len(outlines),
        is_paired=True,
        worst=worst,
        worst_panel=worst_panel,
        min_fill=min_fill,
        most_corners=most_corners,
    )


def get_group(measure: PageMeasure, *, labelled_irregular: bool) -> str | None:
    """Return the group a page belongs to, or None for a page that needs nothing.

    Args:
        measure: How the page's trace compares with its boxes.
        labelled_irregular: True if the page's panel tags label it irregular.

    Returns:
        A key of `GROUPS`, or None where the trace finds the segments' panels and they
        are rectangles.

    """
    if not measure.is_paired:
        return "D" if labelled_irregular else "E"
    if measure.most_corners > MAX_CLEAN_CORNERS:
        return "C" if labelled_irregular else "F"
    if measure.min_fill >= RECTANGLE_FILL:
        return None
    if measure.worst >= BOX_WRONG:
        return "A"
    if measure.worst >= BOX_A_LITTLE_OFF:
        return "B"
    return None


@dataclass(frozen=True)
class PageJob:
    """A page to survey: what it is called, and the files that say what it is.

    Attributes:
        volume: The Fantagraphics volume the page is named by.
        page_str: Its page number in that volume, zero-padded.
        title: The title that owns it.
        srce_file: The image `barks-outline-page` would trace.
        segments_file: Its panel segments.
        tags_file: Its panel tags, which may not exist.

    """

    volume: int
    page_str: str
    title: str
    srce_file: Path
    segments_file: Path
    tags_file: Path

    @property
    def key(self) -> PageKey:
        """The page's volume and page number."""
        return self.volume, self.page_str


@dataclass(frozen=True)
class ListedPage:
    """A row of the list.

    Attributes:
        job: The page.
        group: Its group, a key of `GROUPS`.
        measure: How its trace compares with its boxes.
        labelled_irregular: Its `irregular_panels` label: "yes", "no" or "".
        is_borderless: True if its panel tags measure it as borderless.

    """

    job: PageJob
    group: str
    measure: PageMeasure
    labelled_irregular: str
    is_borderless: bool


@dataclass(frozen=True)
class Surveyed:
    """What became of one page in a survey: a row for the list, or why there is none."""

    job: PageJob
    listed: ListedPage | None
    left_out: str = ""


LEFT_OUT_HAS_OUTLINES = "already has outlines"
LEFT_OUT_NOTHING_TO_DO = "its panels are rectangles the trace agrees with"
LEFT_OUT_NO_FILES = "no image or no segments"
LEFT_OUT_LINKED = "linked from another volume"
LEFT_OUT_MARKED_NO = "marked to stay as boxes"


def _read_irregular_tag(tags_file: Path) -> tuple[str, bool]:
    """Return a page's irregular label and whether it is measured as borderless."""
    if not tags_file.is_file():
        return "", False
    tags = json.loads(tags_file.read_text())
    tag = tags.get("page", {}).get("irregular_panels", {}) if isinstance(tags, dict) else {}
    return tag.get("label") or "", (tag.get("frameless") or 0.0) >= BORDERLESS_MIN


def survey_page(job: PageJob) -> Surveyed:
    """Trace one page and compare the trace with its segments. Nothing is written.

    Args:
        job: The page.

    Returns:
        The page's row for the list, or why it has none.

    """
    if job.srce_file.is_symlink():
        return Surveyed(job, None, LEFT_OUT_LINKED)
    if not job.srce_file.is_file() or not job.segments_file.is_file():
        return Surveyed(job, None, LEFT_OUT_NO_FILES)

    segments = json.loads(job.segments_file.read_text())
    if any(outline is not None for outline in get_panel_outlines(segments)):
        return Surveyed(job, None, LEFT_OUT_HAS_OUTLINES)

    outlines = trace_panel_outlines(load_pil_image_for_reading(job.srce_file))
    measure = measure_page(segments["panels"], outlines)
    label, is_borderless = _read_irregular_tag(job.tags_file)
    group = get_group(measure, labelled_irregular=label == "yes")
    if group is None:
        return Surveyed(job, None, LEFT_OUT_NOTHING_TO_DO)

    return Surveyed(job, ListedPage(job, group, measure, label, is_borderless))


def rank_pages(pages: Iterable[ListedPage]) -> list[ListedPage]:
    """Return a survey's pages in the list's order: by group, the worst box first."""
    return sorted(
        pages, key=lambda page: (page.group, -round(100 * page.measure.worst), page.job.key)
    )


def _list_row(rank: int, page: ListedPage) -> dict[str, str]:
    measure = page.measure
    return {
        "rank": str(rank),
        "group": page.group,
        "volume": str(page.job.volume),
        "page": page.job.page_str,
        "title": page.job.title,
        "panels": str(measure.panels),
        "traced": str(measure.traced),
        "worst_pct": f"{100 * measure.worst:.0f}" if measure.is_paired else "",
        "worst_panel": str(measure.worst_panel) if measure.is_paired else "",
        "most_corners": str(measure.most_corners),
        "labelled_irregular": page.labelled_irregular,
        "borderless": "yes" if page.is_borderless else "",
        "what": GROUPS[page.group],
    }


def _write_rows(list_file: Path, rows: list[dict[str, str]]) -> None:
    with list_file.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LIST_COLUMNS, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def write_lists(pages: Iterable[ListedPage], ranked_file: Path, by_volume_file: Path) -> int:
    """Write the list, worst first, and again in volume and page order.

    Args:
        pages: The pages of the list, in any order.
        ranked_file: Where the list goes with the worst page first.
        by_volume_file: Where the same rows go in volume and page order.

    Returns:
        How many pages are on the list.

    """
    rows = [_list_row(rank, page) for rank, page in enumerate(rank_pages(pages), start=1)]
    _write_rows(ranked_file, rows)
    _write_rows(by_volume_file, sorted(rows, key=lambda row: (int(row["volume"]), row["page"])))
    return len(rows)


def read_list(ranked_file: Path) -> list[dict[str, str]]:
    """Return the rows of a written list, in the file's order."""
    with ranked_file.open(newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def take_off_lists(ranked_file: Path, by_volume_file: Path, pages: Iterable[PageKey]) -> int:
    """Take pages off a written list, in both its orders. The other rows keep their ranks.

    Args:
        ranked_file: The list with the worst page first.
        by_volume_file: The same rows in volume and page order.
        pages: The pages to take off.

    Returns:
        How many pages are left on the list.

    """
    gone = {(str(volume), page_str) for volume, page_str in pages}
    kept = [row for row in read_list(ranked_file) if (row["volume"], row["page"]) not in gone]
    _write_rows(ranked_file, kept)
    _write_rows(by_volume_file, sorted(kept, key=lambda row: (int(row["volume"]), row["page"])))
    return len(kept)


def read_no_pages(no_file: Path) -> dict[PageKey, str]:
    """Return the pages recorded as staying boxes, each with its note.

    Args:
        no_file: The file of them, which need not exist.

    Returns:
        The note for each volume and page.

    """
    if not no_file.is_file():
        return {}
    with no_file.open(newline="") as f:
        return {
            (int(row["volume"]), get_page_str(int(row["page"]))): row.get("note") or ""
            for row in csv.DictReader(f, delimiter="\t")
        }


def add_no_pages(no_file: Path, volume: int, pages: Sequence[int], note: str) -> list[str]:
    """Record pages as staying boxes. Rows already in the file are left as they are.

    Args:
        no_file: The file of them, made if it does not exist.
        volume: The pages' volume.
        pages: Their page numbers.
        note: Why, kept beside each.

    Returns:
        The pages added, zero-padded: those not already recorded.

    """
    recorded = read_no_pages(no_file)
    added = []
    for page in pages:
        page_str = get_page_str(page)
        if (volume, page_str) not in recorded and page_str not in added:
            added.append(page_str)
    if not added:
        return []

    is_new = not no_file.is_file()
    with no_file.open("a", newline="") as f:
        writer = csv.writer(f, delimiter="\t")
        if is_new:
            writer.writerow(NO_COLUMNS)
        writer.writerows((volume, page_str, note) for page_str in added)

    return added


def get_tags_root(comics_database: ComicsDatabase) -> Path:
    """Return the panel tags directory, where the lists and sheets go."""
    return comics_database.get_fantagraphics_panel_segments_root_dir().parent / PANEL_TAGS_DIRNAME


def get_page_jobs(comics_database: ComicsDatabase, titles: list[str]) -> list[PageJob]:
    """Return every panel page of the library once, found as `barks-outline-page` finds it.

    A one-pager is named by its own volume and page, as that command names it, wherever
    its restored page and segments are. Its panel tags are the exception: `barks-ocr`
    keeps a one-pager's under its page of the collection, so that is where its irregular
    label is looked for when its own volume has none.

    An article is not a page of panels and is left out.

    Args:
        comics_database: The comics database.
        titles: Every title.

    Returns:
        The pages, in volume and page order.

    """
    tags_root = get_tags_root(comics_database)

    def tags_dir(volume: int) -> Path:
        return tags_root / comics_database.get_fantagraphics_volume_title(volume)

    one_pagers: dict[PageKey, tuple[str, TitlePages, Path]] = {}
    for one_pager in get_located_one_pagers():
        volume, page = get_one_pager_fanta_vol_and_page(one_pager)
        slot = get_one_pager_collection_slot(one_pager)
        job = one_pager_job(comics_database, one_pager)
        if job is not None and volume is not None and page is not None and slot is not None:
            collection_tags = tags_dir(ONE_PAGER_COLLECTION_VOLUME) / f"{get_page_str(slot)}.json"
            one_pagers[volume, get_page_str(page)] = (
                ENUM_TO_STR_TITLE[one_pager],
                job,
                collection_tags,
            )

    jobs: dict[Path, PageJob] = {}

    def add(key: PageKey, title: str, srce_file: Path, segments_file: Path) -> None:
        tags_file = tags_dir(key[0]) / f"{key[1]}.json"
        if not tags_file.is_file() and key in one_pagers:
            tags_file = one_pagers[key][2]
        jobs.setdefault(
            segments_file, PageJob(key[0], key[1], title, srce_file, segments_file, tags_file)
        )

    # One-pagers first, so that one restored only in the collection is named by its own
    # volume and page and not by the collection's, which finds the same files.
    for key, (title, job, _collection_tags) in one_pagers.items():
        srce_file, segments_file = job.page_pairs[0]
        add(key, title, srce_file, segments_file)

    articles = {ENUM_TO_STR_TITLE[title] for title in NON_COMIC_TITLES}
    stories = [title for title in titles if title not in articles]
    for title_pages in get_titles_to_process(comics_database, stories, None):
        for srce_file, segments_file in title_pages.page_pairs:
            key = title_pages.volume, segments_file.stem
            add(key, title_pages.title, srce_file, segments_file)

    return sorted(jobs.values(), key=lambda job: job.key)


def _all_page_jobs() -> tuple[ComicsDatabase, list[PageJob]]:
    comics_database, titles = get_comic_titles(f"{FIRST_VOLUME_NUMBER}-{LAST_VOLUME_NUMBER}", "")
    return comics_database, get_page_jobs(comics_database, titles)


def _caption(row: dict[str, str]) -> str:
    said = f"{int(row['volume'])}/{row['page']}  {row['group']} #{row['rank']}"
    if row["worst_pct"]:
        return f"{said}  box {row['worst_panel']} off {row['worst_pct']}%"
    return f"{said}  {row['panels']} panels, traced {row['traced']}"


def draw_page_tile(job: PageJob, caption: str) -> PilImage:
    """Return a page drawn small with its trace in red over its boxes in blue.

    Args:
        job: The page.
        caption: What to write above it.

    Returns:
        The tile, `THUMB_SIZE` with a caption band above.

    """
    tile = Image.new("RGB", (THUMB_SIZE[0], THUMB_SIZE[1] + CAPTION_HEIGHT), "white")
    ImageDraw.Draw(tile).text(
        (6, 4), caption, fill=(0, 0, 0), font=ImageFont.load_default(CAPTION_FONT_SIZE)
    )
    if not job.srce_file.is_file() or not job.segments_file.is_file():
        return tile

    traced_image = load_pil_image_for_reading(job.srce_file)
    page = traced_image.convert("RGB")
    draw = ImageDraw.Draw(page)
    for x, y, width, height in json.loads(job.segments_file.read_text())["panels"]:
        draw.rectangle((x, y, x + width, y + height), outline=BOX_COLOUR, width=BOX_LINE_WIDTH)
    for outline in trace_panel_outlines(traced_image):
        points = [(point[0], point[1]) for point in outline]
        draw.line([*points, points[0]], fill=TRACE_COLOUR, width=TRACE_LINE_WIDTH)

    page.thumbnail(THUMB_SIZE)
    tile.paste(page, ((THUMB_SIZE[0] - page.width) // 2, CAPTION_HEIGHT))
    return tile


def make_sheet(tiles: Sequence[PilImage]) -> PilImage:
    """Return tiles of one size laid out `SHEET_COLS` across."""
    width, height = tiles[0].size
    rows = -(-len(tiles) // SHEET_COLS)
    sheet = Image.new("RGB", (SHEET_COLS * width, rows * height), "white")
    for at, tile in enumerate(tiles):
        sheet.paste(tile, ((at % SHEET_COLS) * width, (at // SHEET_COLS) * height))
    return sheet


def _draw_sheet(sheet_file: Path, pages: list[tuple[PageJob, str]]) -> Path:
    make_sheet([draw_page_tile(job, caption) for job, caption in pages]).save(sheet_file)
    return sheet_file


app = typer.Typer(help="List the pages whose panels are not their boxes, and draw them.")


@app.command("pages", help="Write the list of pages a trace disagrees with, by rank and by volume")
def list_pages(
    workers: int = typer.Option(DEFAULT_WORKERS, help="How many pages to trace at once."),
    log_level_str: LogLevelArg = "WARNING",
) -> None:
    """Trace every panel page of the library and write the two lists."""
    init_logging(APP_LOGGING_NAME, "barks-cmds.log", log_level_str)

    comics_database, jobs = _all_page_jobs()
    tags_root = get_tags_root(comics_database)
    no_pages = read_no_pages(tags_root / NO_FILE)
    to_trace = [job for job in jobs if job.key not in no_pages]
    print(f"Tracing {len(to_trace)} pages, {workers} at once. Nothing is written to any page.")

    with ProcessPoolExecutor(max_workers=workers) as pool:
        surveyed = list(pool.map(survey_page, to_trace, chunksize=8))

    listed = [page.listed for page in surveyed if page.listed is not None]
    count = write_lists(listed, tags_root / RANKED_LIST_FILE, tags_root / BY_VOLUME_LIST_FILE)

    in_groups = Counter(page.group for page in listed)
    print(f"\n{count} pages are on the list:")
    for group, what in GROUPS.items():
        print(f"  {group}  {in_groups[group]:5d}  {what}")
    left_out = Counter(page.left_out for page in surveyed if page.listed is None)
    left_out[LEFT_OUT_MARKED_NO] = len(jobs) - len(to_trace)
    print("Left off it:")
    for why, number in left_out.most_common():
        print(f"     {number:5d}  {why}")
    print(f'\nWorst first: "{tags_root / RANKED_LIST_FILE}"')
    print(f'By volume:   "{tags_root / BY_VOLUME_LIST_FILE}"')


@app.command("sheets", help="Draw the listed pages, a volume at a time, with trace and boxes")
def draw_sheets(
    volumes_str: str = typer.Option("", "--volume", "-v", help="Volumes to draw: 9, or 8-10."),
    groups: str = typer.Option(DEFAULT_SHEET_GROUPS, help="The groups to draw, as ABCD."),
    workers: int = typer.Option(DEFAULT_WORKERS, help="How many sheets to draw at once."),
    log_level_str: LogLevelArg = "WARNING",
) -> None:
    """Draw the pages of the written list, with each volume's old sheets replaced."""
    init_logging(APP_LOGGING_NAME, "barks-cmds.log", log_level_str)

    groups = groups.upper()
    if unknown := sorted(set(groups) - set(GROUPS)):
        msg = f"--groups takes letters of {''.join(GROUPS)}, not {''.join(unknown)}."
        raise typer.BadParameter(msg)

    comics_database, jobs = _all_page_jobs()
    tags_root = get_tags_root(comics_database)
    ranked_file = tags_root / RANKED_LIST_FILE
    if not ranked_file.is_file():
        msg = f'There is no list to draw, "{ranked_file}": write it first, with "pages".'
        raise typer.BadParameter(msg)

    job_for = {job.key: job for job in jobs}
    wanted_volumes = set(intspan(volumes_str)) if volumes_str else None
    by_volume: dict[int, list[tuple[PageJob, str]]] = {}
    for row in sorted(read_list(ranked_file), key=lambda row: (int(row["volume"]), row["page"])):
        key = int(row["volume"]), row["page"]
        is_wanted = wanted_volumes is None or key[0] in wanted_volumes
        if is_wanted and row["group"] in groups and key in job_for:
            by_volume.setdefault(key[0], []).append((job_for[key], _caption(row)))

    to_draw: list[tuple[Path, list[tuple[PageJob, str]]]] = []
    for volume, volume_pages in by_volume.items():
        sheet_dir = (
            tags_root / SHEETS_SUBDIR / comics_database.get_fantagraphics_volume_title(volume)
        )
        sheet_dir.mkdir(parents=True, exist_ok=True)
        for old_sheet in sheet_dir.glob("sheet-*.png"):
            old_sheet.unlink()
        for at in range(0, len(volume_pages), PAGES_PER_SHEET):
            sheet_file = sheet_dir / f"sheet-{at // PAGES_PER_SHEET + 1:02d}.png"
            to_draw.append((sheet_file, volume_pages[at : at + PAGES_PER_SHEET]))

    num_pages = sum(len(sheet_pages) for _file, sheet_pages in to_draw)
    print(f"Drawing {num_pages} pages of groups {groups} on {len(to_draw)} sheets.")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        sheet_files = [sheet_file for sheet_file, _pages in to_draw]
        sheets_pages = [sheet_pages for _file, sheet_pages in to_draw]
        for sheet_file in pool.map(_draw_sheet, sheet_files, sheets_pages):
            print(f'  "{sheet_file}"')


@app.command("no", help="Record pages that are to stay as boxes, so they leave the list")
def mark_no(
    pages: Annotated[list[int], typer.Argument(help="The pages' numbers in the volume.")],
    volume: int = typer.Option(..., "--volume", "-v", help="The pages' volume."),
    note: str = typer.Option("", help="Why, kept beside each page."),
    log_level_str: LogLevelArg = "WARNING",
) -> None:
    """Add listed pages to the file of those that stay as boxes, and take them off the lists."""
    init_logging(APP_LOGGING_NAME, "barks-cmds.log", log_level_str)

    tags_root = get_tags_root(ComicsDatabase())
    no_file = tags_root / NO_FILE
    ranked_file = tags_root / RANKED_LIST_FILE
    if not ranked_file.is_file():
        msg = f'There is no list to take pages off, "{ranked_file}": write it first, with "pages".'
        raise typer.BadParameter(msg)

    # Only a page that is on the list is recorded. A mistyped number is then either
    # refused, or is another listed page and is named here for what it is.
    listed = {(int(row["volume"]), row["page"]): row for row in read_list(ranked_file)}
    recorded = read_no_pages(no_file)
    to_record: list[int] = []
    refused: list[str] = []
    for page in dict.fromkeys(pages):
        key = volume, get_page_str(page)
        name = f"{volume}/{key[1]}"
        if key in recorded:
            print(f'{name} is recorded already: "{recorded[key]}". Left as it is.')
        elif key in listed:
            to_record.append(page)
            print(f"{name}  {listed[key]['title']}, group {listed[key]['group']}: recorded.")
        else:
            refused.append(name)

    if to_record:
        add_no_pages(no_file, volume, to_record, note)
        # Off the lists now: the next survey would do it, and that is minutes away.
        left = take_off_lists(
            ranked_file,
            tags_root / BY_VOLUME_LIST_FILE,
            [(volume, get_page_str(page)) for page in to_record],
        )
        print(f'{len(to_record)} page(s) recorded in "{no_file}". {left} are left on the list.')

    if refused:
        print(
            f"NOT recorded, as not on the list: {', '.join(refused)}. A page is off the list"
            " if it has outlines, if its panels are rectangles the trace agrees with, or if"
            " it is not a panel page of the volume."
        )
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
