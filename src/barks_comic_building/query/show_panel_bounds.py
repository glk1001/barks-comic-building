"""Show a title's restored pages with their panels drawn on them.

Both kinds of panel are shown, each page by what its panel segments hold. An ordinary
panel is its box. A panel of a page that has outlines - one a rectangle cannot hold, an
L-shaped panel or one beside a slanted gutter - is drawn as its outline, with the box
round it drawn thinly in another colour. This is what such a page's outlines are checked
with before they are trusted, so the box is shown too: it is what everything that does
not know about outlines takes the panel to be.

Nothing here tells the two kinds apart. The panels come from `TitlePanelBoxes`, which
gives a panel its outline when the segments have one, and `draw_panel_bounds_on_image`
draws whichever it is given.

The `b` key takes the bounds off the page and puts them back, to see the art they cover -
a gutter, the corner of a frame. Each page is kept as it is, with its panels beside it,
and the bounds are drawn on a copy as the page is shown.

When the window closes, how many panels the page has is the last thing written: for the
page asked for, and for the page on screen at the end when that is another one. The
count is easy to forget to check by eye, and it is what tells a trace that joined two
panels from one that found them all.
"""

from dataclasses import dataclass
from pathlib import Path

import cv2 as cv
import typer
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE, STR_TITLE_TO_ENUM, Titles
from barks_fantagraphics.comic_book import get_page_str
from barks_fantagraphics.comic_book_info import (
    ONE_PAGERS,
    get_one_pager_fanta_vol_and_page,
)
from barks_fantagraphics.comics_consts import PNG_FILE_EXT, RESTORABLE_PAGE_TYPES
from barks_fantagraphics.comics_database import ComicsDatabase
from barks_fantagraphics.comics_helpers import (
    draw_panel_bounds_on_image,
    get_title_from_volume_page,
)
from barks_fantagraphics.panel_boxes import (
    PagePanelBoxes,
    TitlePanelBoxes,
    check_page_panel_boxes,
)
from barks_kivy_ui.page_viewer import KivyPageViewer, pil_to_texture
from comic_utils.comic_consts import JSON_FILE_EXT, SVG_FILE_EXT
from comic_utils.common_typer_options import LogLevelArg, TitleArg
from comic_utils.cv_image_utils import get_bw_image_from_alpha, validate_page_bw_image
from loguru import logger
from PIL import Image

from barks_comic_building.build.stage_one_pagers import get_staged_links_by_title
from barks_comic_building.cli_setup import init_logging

APP_LOGGING_NAME = "span"

TOGGLE_BOUNDS_KEY = "b"


@dataclass(frozen=True, slots=True)
class BoundsPage:
    """One restored page as it is, and its panels.

    Attributes:
        fanta_page: The page's number in its volume, zero-padded.
        image: The page, with nothing drawn on it.
        panel_boxes: Its panels, from its segments file.

    """

    fanta_page: str
    image: Image.Image
    panel_boxes: PagePanelBoxes

    def get_image(self, *, show_bounds: bool = True) -> Image.Image:
        """Return the page to show: with its panels drawn on a copy, or as it is."""
        if not show_bounds:
            return self.image
        image = self.image.copy()
        draw_panel_bounds_on_image(image, self.panel_boxes)
        return image

    def describe_panel_count(self) -> str:
        """Return how many panels the page has, and how many of them are outlines."""
        panels = self.panel_boxes.panel_boxes
        count = f"Page {self.fanta_page}: {len(panels)} panel{'' if len(panels) == 1 else 's'}"
        outlined = sum(1 for panel in panels if panel.outline is not None)
        return f"{count}, {outlined} of them outlines." if outlined else f"{count}."


def get_panel_count_lines(opened_on: BoundsPage | None, closed_on: BoundsPage) -> list[str]:
    """Return what to write when the window closes: each page's panel count, once.

    Args:
        opened_on: The page asked for, or None when no page was asked for.
        closed_on: The page on screen when the window closed.

    Returns:
        The page asked for's count, then the page on screen's when that is another page.

    """
    pages = [closed_on] if opened_on is None or opened_on is closed_on else [opened_on, closed_on]
    return [page.describe_panel_count() for page in pages]


def _load_page(png_file: Path, page_panel_boxes: PagePanelBoxes) -> Image.Image:
    """Return one restored page, ready for its panels to be drawn on: boxes, or outlines.

    Args:
        png_file: The restored svg's png rendering.
        page_panel_boxes: That page's panels, from its segments file.

    Returns:
        The page image, ready for the viewer.

    Raises:
        FileNotFoundError: If the page png is not there.

    """
    if not png_file.is_file():
        msg = f'Page PNG not found: "{png_file}".'
        raise FileNotFoundError(msg)

    bw_image = get_bw_image_from_alpha(png_file)
    validate_page_bw_image(bw_image, png_file)
    pil_image = Image.fromarray(cv.merge([bw_image, bw_image, bw_image])).convert("RGBA")

    check_page_panel_boxes(pil_image.size, page_panel_boxes)

    return pil_image


def page_home_file(link: Path, source: Path) -> Path:
    """Return the page's own file: the volume's when it has one, else the collection's.

    The two read the same bytes whenever the slot is a link, so this is about which path
    a message names. It should be the one the work is done in - the volume's - because
    that is where the `bounded` override goes and where `barks-batch-panel-bounds` is
    re-run. A one-pager whose volume never restored it has no source at all, and then the
    collection really is its home.

    Args:
        link: The collection's staged slot.
        source: The file in the one-pager's own volume, which may not exist.

    Returns:
        The path to read the page from.

    """
    return source if source.is_file() else link


def one_pager_where(title: Titles) -> str:
    """Return where a one-pager's page lives, for the window title - "Vol 20, page 095"."""
    volume, page = get_one_pager_fanta_vol_and_page(title)
    if volume is None or page is None:
        return "no authored location"

    return f"Vol {volume}, page {get_page_str(page)}"


def one_pager_page_images(comics_database: ComicsDatabase, title: Titles) -> list[BoundsPage]:
    """Return the one page of a one-pager, labelled by the volume it really lives in.

    A one-pager has no `.ini` of its own - it is a member of the `All One-Pagers`
    collection - so `get_comic_book` cannot open it and neither can
    `TitlePanelBoxes.get_page_panel_boxes`, which is where this used to raise
    `TitleNotFoundError` with a "did you mean" suggestion naming an unrelated story.

    The collection is where the page is reachable, and the stager is asked for the paths
    rather than the collection page number being worked out again here - it owns that
    numbering. Going to the home volume's trees directly would look simpler and is wrong:
    a one-pager whose volume never restored it has its only restored png and segments
    file *in* the collection, written there by a pipeline run over the collection itself.
    `Art Appreciation` is in that state, with nothing at all under volume 28.

    The page is labelled with its volume page rather than its collection page, because
    that is the page the `bounded` override and the `barks-batch-panel-bounds` re-run are
    both keyed by - the collection page number is only how the file was reached.

    Args:
        comics_database: The comics database supplying the volume directory paths.
        title: The one-pager to show.

    Returns:
        The single page and its label, or empty if the one-pager has no authored location.

    """
    links = get_staged_links_by_title(comics_database).get(title)
    if not links:
        logger.error(
            f'"{ENUM_TO_STR_TITLE[title]}" is a one-pager with no authored location,'
            f" so it is not staged into the collection and has no page to show."
        )
        return []

    png_file = next(
        page_home_file(link, source)
        for link, source in links
        if link.name.endswith(SVG_FILE_EXT + PNG_FILE_EXT)
    )
    segments_file = next(
        page_home_file(link, source) for link, source in links if link.suffix == JSON_FILE_EXT
    )

    _volume, volume_page = get_one_pager_fanta_vol_and_page(title)
    label = get_page_str(volume_page) if volume_page is not None else png_file.stem

    page_panel_boxes = TitlePanelBoxes(comics_database).get_panel_boxes(segments_file, label)

    return [BoundsPage(label, _load_page(png_file, page_panel_boxes), page_panel_boxes)]


def _build_page_images(comics_database: ComicsDatabase, title: str) -> list[BoundsPage]:
    comic = comics_database.get_comic_book(title)
    svg_files = comic.get_srce_restored_svg_story_files(RESTORABLE_PAGE_TYPES)
    title_pages_panel_boxes = TitlePanelBoxes(comics_database).get_page_panel_boxes(
        STR_TITLE_TO_ENUM[title]
    )

    pages = []
    for svg_file in svg_files:
        page_panel_boxes = title_pages_panel_boxes.pages[svg_file.stem]
        png_file = Path(str(svg_file) + PNG_FILE_EXT)
        pages.append(
            BoundsPage(svg_file.stem, _load_page(png_file, page_panel_boxes), page_panel_boxes)
        )
    return pages


class PanelBoundsViewer(KivyPageViewer):
    """The page viewer, with the panels' bounds drawn on each page and a key to hide them."""

    def __init__(self, *, window_title: str, pages: list[BoundsPage], start_page: int) -> None:
        super().__init__(
            window_title=window_title,
            pages=[(page.fanta_page, page.image) for page in pages],
            start_page=start_page,
        )
        self._bounds_pages = pages
        self.show_bounds = True

    @property
    def current_page(self) -> BoundsPage:
        """The page on screen, or that was when the window closed."""
        return self._bounds_pages[self._index]

    def toggle_bounds(self) -> None:
        """Take the bounds off the pages if they are on, else put them back."""
        self.show_bounds = not self.show_bounds
        self._show_current()

    # Named as the viewer names them, underscores and all, so this can stand in for its own.
    def _on_key_down(
        self,
        _window: object,
        key: int,
        _scancode: int,
        _codepoint: str | None,
        _modifiers: list[str],
    ) -> bool:
        if _codepoint == TOGGLE_BOUNDS_KEY and "ctrl" not in _modifiers:
            self.toggle_bounds()
            return True
        return super()._on_key_down(_window, key, _scancode, _codepoint, _modifiers)

    def _show_current(self) -> None:
        page = self._bounds_pages[self._index]
        assert self._page_label is not None
        assert self._image_widget is not None

        bounds = "on" if self.show_bounds else "off"
        self._page_label.text = (
            f"Page {self._index + 1} of {len(self._bounds_pages)}   [fanta: {page.fanta_page}]"
            f"   bounds {bounds} ({TOGGLE_BOUNDS_KEY} to toggle)"
        )
        self._image_widget.texture = pil_to_texture(page.get_image(show_bounds=self.show_bounds))


def show_panel_bounds(
    comics_database: ComicsDatabase,
    title: str,
    start_fanta_page: str | None = None,
) -> None:
    """Display panel-bounds overlays for ``title`` in a Kivy viewer window.

    Args:
        comics_database: The comics database used to resolve the title.
        title: The Barks title to display.
        start_fanta_page: Fanta page string (e.g. ``"202"``) to open on. If ``None`` or
            not found among the title's restorable pages, the first page is shown. A
            one-pager's single page is labelled by its volume page, so the page asked for
            here is the page shown.

    """
    logger.info(f'Showing panel bounds for "{title}"...')

    # A one-pager is not a story the database holds, so it cannot be opened as a comic
    # book at all - see `one_pager_page_images` for where its one page is reachable.
    title_enum = STR_TITLE_TO_ENUM[title]
    window_title = f"Panel bounds — {title}"
    if title_enum in ONE_PAGERS:
        pages = one_pager_page_images(comics_database, title_enum)
        window_title = f"{window_title} ({one_pager_where(title_enum)})"
    else:
        pages = _build_page_images(comics_database, title)

    if not pages:
        logger.error(f'No restorable pages found for "{title}".')
        return

    start_page = 1
    opened_on = None
    if start_fanta_page is not None:
        fanta_pages = [page.fanta_page for page in pages]
        if start_fanta_page in fanta_pages:
            start_page = fanta_pages.index(start_fanta_page) + 1
            opened_on = pages[start_page - 1]
        else:
            logger.warning(
                f'Fanta page "{start_fanta_page}" not found in "{title}"; showing first page.'
            )

    viewer = PanelBoundsViewer(
        window_title=window_title,
        pages=pages,
        start_page=start_page,
    )
    viewer.run()

    for line in get_panel_count_lines(opened_on, viewer.current_page):
        print(line)  # noqa: T201 -- the count is for the person at the terminal, not the log.


app = typer.Typer()


@app.command(help="Show panel bounds for a title")
def main(
    title_str: TitleArg = "",
    volume: int | None = typer.Option(
        None,
        "--volume",
        "-v",
        help="Fanta volume; use with --fanta-page to look up the title. "
        "Mutually exclusive with --title.",
    ),
    fanta_page: int | None = typer.Option(
        None,
        "--fanta-page",
        "-p",
        help="Fanta volume page to open on; use with --volume. Mutually exclusive with --title.",
    ),
    log_level_str: LogLevelArg = "DEBUG",
) -> None:
    init_logging(APP_LOGGING_NAME, "barks-cmds.log", log_level_str)

    using_volume = volume is not None or fanta_page is not None
    if title_str and using_volume:
        msg = "Options --title and --volume/--fanta-page are mutually exclusive."
        raise typer.BadParameter(msg)
    if title_str and title_str not in STR_TITLE_TO_ENUM:
        msg = f'"{title_str}" is not a title. Use barks-verify-title to find the one meant.'
        raise typer.BadParameter(msg)

    comics_database = ComicsDatabase()

    start_fanta_page: str | None = None
    if using_volume:
        if volume is None or fanta_page is None:
            msg = "Options --volume and --fanta-page must be given together."
            raise typer.BadParameter(msg)
        start_fanta_page = get_page_str(fanta_page)
        title_str, _ = get_title_from_volume_page(comics_database, volume, start_fanta_page)
        if not title_str:
            msg = f'No title found for volume {volume}, page "{start_fanta_page}".'
            raise typer.BadParameter(msg)
        logger.info(f'Resolved volume {volume}, page "{start_fanta_page}" -> title="{title_str}".')

    if not title_str:
        msg = "Must pass --title, or --volume with --fanta-page."
        raise typer.BadParameter(msg)

    show_panel_bounds(comics_database, title_str, start_fanta_page)


if __name__ == "__main__":
    app()
