"""Tests for showing a one-pager's panel bounds.

A one-pager has no `.ini` of its own - it is a member of the `All One-Pagers` collection
- so `get_comic_book` cannot open it. `barks-show-panel-bounds` asked for one anyway and
died with `TitleNotFoundError: Could not find title "Dogged Determination". Did you mean
"Foxy Relations"?`, which reads like a misspelling rather than a whole class of title the
lookup cannot reach. The resolution step above it already knew better:
`get_title_from_volume_page` checks `ONE_PAGER_LOCATIONS` first and had returned the
right title.

That made the tool unusable for exactly the pages the integrity report sends you to,
since a one-pager's pages are only ever checked through the collection.

Two things about the fix are decisions rather than mechanism, and are what this file
pins. The page is reached through the collection, never through the home volume's trees
directly - `Art Appreciation` has no restored png and no segments file under volume 28 at
all, only under the collection, so the direct route would fail on it. And the page is
*labelled* with its volume page, because that is what the `bounded` override and the
`barks-batch-panel-bounds` re-run are keyed by; the collection page number is only how
the file was reached.

The last part is about the two kinds of panel. A page whose panels a rectangle cannot
hold has an outline for each, and this is the program such a page is checked with before
its outlines are trusted. So it has to show an outline where there is one and a box where
there is not, page by page, on both of its routes - and a page without outlines has to
look exactly as it always did.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, ClassVar, cast

import pytest
from barks_fantagraphics.barks_titles import Titles
from barks_fantagraphics.panel_boxes import PagePanelBoxes, TitlePanelBoxes
from PIL import Image

from barks_comic_building.query import show_panel_bounds as spb
from barks_comic_building.query.show_panel_bounds import (
    TOGGLE_BOUNDS_KEY,
    BoundsPage,
    PanelBoundsViewer,
    _build_page_images,
    _load_page,
)

if TYPE_CHECKING:
    from pathlib import Path

    from barks_fantagraphics.comics_database import ComicsDatabase

# Every path under test reaches the database only through functions this file stands in
# for, so there is nothing for a real one to answer.
NO_DATABASE = cast("ComicsDatabase", None)

ONE_PAGER = Titles.DOGGED_DETERMINATION
VOLUME = 20
VOLUME_PAGE = 95
COLLECTION_PAGE = "593"

PAGE_SIZE = (400, 600)
PANELS = [[10, 10, 180, 280], [210, 10, 180, 280], [10, 310, 380, 280]]
OVERALL_BOUNDS = [10, 10, 389, 589]


def write_page_png(path: Path) -> Path:
    """Write a page png that passes `validate_page_bw_image` - white ground, black ink."""
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGBA", PAGE_SIZE, (255, 255, 255, 255))
    image.paste((0, 0, 0, 255), (50, 50, 150, 150))
    image.save(path)

    return path


# The same page with its top two panels as they really are: an L-shaped panel across the
# top and down the right, and a panel in its corner. The third is an ordinary rectangle.
OUTLINES = [
    [[10, 10], [389, 10], [389, 289], [210, 289], [210, 150], [10, 150]],
    [[10, 170], [190, 170], [190, 289], [10, 289]],
    [[10, 310], [389, 310], [389, 589], [10, 589]],
]
OUTLINED_PANELS = [[10, 10, 380, 280], [10, 170, 181, 120], [10, 310, 380, 280]]

GREEN = (0, 128, 0, 255)  # a panel's shape
BLUE = (0, 90, 255, 255)  # the box round a panel that has an outline
# On the left side of the L's box, between the L and the panel in its corner. The box is
# three pixels wide there and the overall bound, drawn over it, covers the outer two.
ON_THE_LS_BOX_ONLY = (12, 160)
ON_THE_LS_INNER_EDGE = (100, 150)


def write_segments(path: Path, *, with_outlines: bool = False) -> Path:
    """Write a panel segments json matching `PAGE_SIZE`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    segments: dict[str, Any] = {
        "size": list(PAGE_SIZE),
        "panels": OUTLINED_PANELS if with_outlines else PANELS,
        "overall_bounds": OVERALL_BOUNDS,
    }
    if with_outlines:
        segments["outlines"] = OUTLINES
    path.write_text(json.dumps(segments))

    return path


def has_colour(image: Image.Image, colour: tuple[int, int, int, int]) -> bool:
    """Return whether any pixel of the image is exactly this colour."""
    colours = image.getcolors(maxcolors=image.width * image.height)
    assert colours is not None

    return any(pixel == colour for _count, pixel in colours)


class Staged:
    """One one-pager's staged candidates, as `stage_one_pagers` hands them over.

    Only the two the viewer reads are filled in - the svg's png rendering and the panel
    segments - each as the `(collection slot, home volume file)` pair the stager returns.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.collection = tmp_path / "collection"
        self.volume = tmp_path / f"volume-{VOLUME}"

        self.png_link = self.collection / f"{COLLECTION_PAGE}.svg.png"
        self.png_source = self.volume / f"{VOLUME_PAGE:03d}.svg.png"
        self.segments_link = self.collection / f"{COLLECTION_PAGE}.json"
        self.segments_source = self.volume / f"{VOLUME_PAGE:03d}.json"

    def stage_from_the_volume(self) -> None:
        """Set up the ordinary shape: the volume holds the files, the collection links them."""
        write_page_png(self.png_source)
        write_segments(self.segments_source)
        self.png_link.parent.mkdir(parents=True, exist_ok=True)
        self.png_link.symlink_to(self.png_source)
        self.segments_link.symlink_to(self.segments_source)

    def own_it_in_the_collection(self) -> None:
        """Set up `Art Appreciation`: only the collection has this page.

        Its volume never restored it, so the home-volume route would find nothing at all.
        """
        write_page_png(self.png_link)
        write_segments(self.segments_link)

    @property
    def links(self) -> list[tuple[Path, Path]]:
        return [
            (self.png_link, self.png_source),
            (self.segments_link, self.segments_source),
        ]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Stand in for the stager and the location table."""
        monkeypatch.setattr(spb, "get_staged_links_by_title", lambda _db: {ONE_PAGER: self.links})
        monkeypatch.setattr(
            spb, "get_one_pager_fanta_vol_and_page", lambda _title: (VOLUME, VOLUME_PAGE)
        )


@pytest.fixture
def staged(tmp_path: Path) -> Staged:
    return Staged(tmp_path)


class TestWhichFileIsThePagesOwn:
    def test_the_volumes_file_wins_when_it_has_one(self, staged: Staged) -> None:
        staged.stage_from_the_volume()

        assert spb.page_home_file(staged.png_link, staged.png_source) == staged.png_source

    def test_the_collection_is_home_when_the_volume_has_nothing(self, staged: Staged) -> None:
        # The two read the same bytes through a link, so this is about which path a
        # message names - and it should name where the work is done.
        staged.own_it_in_the_collection()

        assert spb.page_home_file(staged.png_link, staged.png_source) == staged.png_link


class TestWhereThePageLives:
    def test_a_located_one_pager_names_its_volume_and_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            spb, "get_one_pager_fanta_vol_and_page", lambda _title: (VOLUME, VOLUME_PAGE)
        )

        assert spb.one_pager_where(ONE_PAGER) == "Vol 20, page 095"

    def test_an_unlocated_one_pager_says_so_instead_of_raising(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(spb, "get_one_pager_fanta_vol_and_page", lambda _title: (None, None))

        assert spb.one_pager_where(ONE_PAGER) == "no authored location"


class TestBuildingTheOnePagersPage:
    def test_a_staged_one_pager_yields_its_single_page(
        self, staged: Staged, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        staged.stage_from_the_volume()
        staged.install(monkeypatch)

        pages = spb.one_pager_page_images(NO_DATABASE, ONE_PAGER)

        assert len(pages) == 1
        assert pages[0].fanta_page == "095", "the volume page, not the collection page"
        assert pages[0].image.size == PAGE_SIZE

    def test_a_collection_owned_one_pager_still_yields_its_page(
        self, staged: Staged, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The case the home-volume route would have failed on: nothing under the volume.
        staged.own_it_in_the_collection()
        staged.install(monkeypatch)

        assert not staged.png_source.exists()
        assert len(spb.one_pager_page_images(NO_DATABASE, ONE_PAGER)) == 1

    def test_an_unstaged_one_pager_reports_rather_than_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A location that is still a placeholder stages nothing, and a KeyError out of
        # here would say nothing about why.
        monkeypatch.setattr(spb, "get_staged_links_by_title", lambda _db: {})

        assert spb.one_pager_page_images(NO_DATABASE, ONE_PAGER) == []


class FakeViewer:
    """Records what the viewer was asked to show, instead of opening a window.

    The window "closes" on the page it opened on, unless `closes_on` names another.
    """

    last: ClassVar[dict[str, Any]] = {}
    closes_on: ClassVar[int | None] = None

    def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401
        FakeViewer.last = kwargs

    def run(self) -> None:
        return

    @property
    def current_page(self) -> BoundsPage:
        closes_on = FakeViewer.closes_on
        index = self.last["start_page"] - 1 if closes_on is None else closes_on
        return self.last["pages"][index]


class TestWhichBuilderIsUsed:
    def test_a_one_pager_does_not_go_through_get_comic_book(
        self, staged: Staged, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        staged.stage_from_the_volume()
        staged.install(monkeypatch)
        monkeypatch.setattr(spb, "PanelBoundsViewer", FakeViewer)

        def fail(*_args: object, **_kwargs: object) -> None:
            pytest.fail("a one-pager must not be opened as a comic book")

        monkeypatch.setattr(spb, "_build_page_images", fail)

        spb.show_panel_bounds(NO_DATABASE, "Dogged Determination", "095")

        assert FakeViewer.last["start_page"] == 1
        assert "Vol 20, page 095" in FakeViewer.last["window_title"]

    def test_an_ordinary_title_still_takes_the_comic_book_route(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        page = _bounds_page(tmp_path, "011")
        monkeypatch.setattr(spb, "_build_page_images", lambda _db, _title: [page])
        monkeypatch.setattr(spb, "PanelBoundsViewer", FakeViewer)

        def fail(*_args: object, **_kwargs: object) -> None:
            pytest.fail("an ordinary story must not go through the collection")

        monkeypatch.setattr(spb, "one_pager_page_images", fail)

        spb.show_panel_bounds(NO_DATABASE, "Frozen Gold", "011")

        # No location suffix: an ordinary story is not staged from anywhere.
        assert FakeViewer.last["window_title"] == "Panel bounds — Frozen Gold"


def _bounds_page(tmp_path: Path, fanta_page: str, *, with_outlines: bool = False) -> BoundsPage:
    """Return a real page, three panels, with outlines or without."""
    segments = write_segments(tmp_path / f"{fanta_page}.json", with_outlines=with_outlines)
    page_boxes = TitlePanelBoxes(NO_DATABASE).get_panel_boxes(segments, fanta_page)
    return BoundsPage(fanta_page, Image.new("RGBA", PAGE_SIZE), page_boxes)


class TestThePanelCountIsWrittenAtTheEnd:
    """The count is easy to forget to check by eye, so it is written when the window closes."""

    def test_a_page_of_boxes_says_how_many(self, tmp_path: Path) -> None:
        assert _bounds_page(tmp_path, "061").describe_panel_count() == "Page 061: 3 panels."

    def test_a_page_with_outlines_says_how_many_of_them_are(self, tmp_path: Path) -> None:
        page = _bounds_page(tmp_path, "062", with_outlines=True)

        assert page.describe_panel_count() == "Page 062: 3 panels, 3 of them outlines."

    def test_the_page_asked_for_is_written_last(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pages = [_bounds_page(tmp_path, "061"), _bounds_page(tmp_path, "062", with_outlines=True)]
        monkeypatch.setattr(spb, "_build_page_images", lambda _db, _title: pages)
        monkeypatch.setattr(spb, "PanelBoundsViewer", FakeViewer)
        monkeypatch.setattr(FakeViewer, "closes_on", None)

        spb.show_panel_bounds(NO_DATABASE, "Frozen Gold", "062")

        assert capsys.readouterr().out.splitlines() == ["Page 062: 3 panels, 3 of them outlines."]

    def test_a_page_paged_on_to_is_written_after_the_page_asked_for(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pages = [_bounds_page(tmp_path, "061"), _bounds_page(tmp_path, "062", with_outlines=True)]
        monkeypatch.setattr(spb, "_build_page_images", lambda _db, _title: pages)
        monkeypatch.setattr(spb, "PanelBoundsViewer", FakeViewer)
        monkeypatch.setattr(FakeViewer, "closes_on", 0)

        spb.show_panel_bounds(NO_DATABASE, "Frozen Gold", "062")

        assert capsys.readouterr().out.splitlines() == [
            "Page 062: 3 panels, 3 of them outlines.",
            "Page 061: 3 panels.",
        ]

    def test_with_no_page_asked_for_only_the_page_on_screen_is_written(
        self, tmp_path: Path
    ) -> None:
        page = _bounds_page(tmp_path, "061")

        assert spb.get_panel_count_lines(None, page) == ["Page 061: 3 panels."]


class FakeComic:
    """A story whose restored pages are the svg files it was given."""

    def __init__(self, svg_files: list[Path]) -> None:
        self._svg_files = svg_files

    def get_srce_restored_svg_story_files(self, _page_types: object) -> list[Path]:
        return self._svg_files


class FakeDatabase:
    """Hands out the one story, whatever title is asked for."""

    def __init__(self, comic: FakeComic) -> None:
        self._comic = comic

    def get_comic_book(self, _title: str) -> FakeComic:
        return self._comic


class TestBothKindsOfPanel:
    @staticmethod
    def _page_boxes(segments_file: Path, label: str = "062") -> PagePanelBoxes:
        return TitlePanelBoxes(NO_DATABASE).get_panel_boxes(segments_file, label)

    @staticmethod
    def _drawn(png: Path, page_boxes: PagePanelBoxes) -> Image.Image:
        return BoundsPage("062", _load_page(png, page_boxes), page_boxes).get_image()

    def test_a_page_with_outlines_shows_each_outline_and_its_box(self, tmp_path: Path) -> None:
        png = write_page_png(tmp_path / "062.svg.png")
        segments = write_segments(tmp_path / "062.json", with_outlines=True)

        image = self._drawn(png, self._page_boxes(segments))

        assert image.getpixel(ON_THE_LS_INNER_EDGE) == GREEN
        assert image.getpixel(ON_THE_LS_BOX_ONLY) == BLUE

    def test_a_page_without_outlines_looks_as_it_always_did(self, tmp_path: Path) -> None:
        png = write_page_png(tmp_path / "061.svg.png")
        segments = write_segments(tmp_path / "061.json")

        image = self._drawn(png, self._page_boxes(segments, "061"))

        # Each panel is its box, heavily, and nothing is drawn in the outlined box's colour.
        assert image.getpixel((100, 12)) == GREEN
        assert not has_colour(image, BLUE)

    def test_a_one_pager_with_outlines_shows_them(
        self, staged: Staged, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        staged.stage_from_the_volume()
        write_segments(staged.segments_source, with_outlines=True)
        staged.install(monkeypatch)

        [page] = spb.one_pager_page_images(NO_DATABASE, ONE_PAGER)
        image = page.get_image()

        assert page.fanta_page == "095"
        assert image.getpixel(ON_THE_LS_INNER_EDGE) == GREEN
        assert image.getpixel(ON_THE_LS_BOX_ONLY) == BLUE

    def test_a_title_can_mix_pages_with_outlines_and_pages_without(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each page is drawn by what its own segments file holds."""
        svg_files = [tmp_path / "061.svg", tmp_path / "062.svg"]
        for svg_file in svg_files:
            write_page_png(tmp_path / f"{svg_file.name}.png")
        segments = {
            "061": write_segments(tmp_path / "061.json"),
            "062": write_segments(tmp_path / "062.json", with_outlines=True),
        }

        class FakeTitlePanelBoxes:
            def __init__(self, _database: object) -> None:
                pass

            def get_page_panel_boxes(self, _title: Titles) -> Any:  # noqa: ANN401
                pages = {
                    page: TestBothKindsOfPanel._page_boxes(file, page)
                    for page, file in segments.items()
                }
                return type("Pages", (), {"pages": pages})

        monkeypatch.setattr(spb, "TitlePanelBoxes", FakeTitlePanelBoxes)
        database = cast("ComicsDatabase", FakeDatabase(FakeComic(svg_files)))

        pages = {
            page.fanta_page: page.get_image()
            for page in _build_page_images(database, "Frozen Gold")
        }

        assert list(pages) == ["061", "062"]
        assert not has_colour(pages["061"], BLUE)
        assert pages["062"].getpixel(ON_THE_LS_BOX_ONLY) == BLUE


class _Shown:
    """Stands in for the viewer's label and image widget: keeps what it is given."""

    text = ""
    texture: Any = None


class TestTheBoundsCanBeHidden:
    @pytest.fixture
    def viewer(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PanelBoundsViewer:
        png = write_page_png(tmp_path / "062.svg.png")
        page_boxes = TitlePanelBoxes(NO_DATABASE).get_panel_boxes(
            write_segments(tmp_path / "062.json", with_outlines=True), "062"
        )
        page = BoundsPage("062", _load_page(png, page_boxes), page_boxes)
        # The texture is the image itself, so what would be shown can be looked at.
        monkeypatch.setattr(spb, "pil_to_texture", lambda image: image)
        viewer = PanelBoundsViewer(window_title="Panel bounds", pages=[page], start_page=1)
        viewer._page_label = cast("Any", _Shown())  # noqa: SLF001
        viewer._image_widget = cast("Any", _Shown())  # noqa: SLF001
        return viewer

    @staticmethod
    def _shown(viewer: PanelBoundsViewer) -> tuple[str, Image.Image]:
        assert viewer._page_label is not None  # noqa: SLF001
        assert viewer._image_widget is not None  # noqa: SLF001
        return viewer._page_label.text, viewer._image_widget.texture  # noqa: SLF001

    def test_the_bounds_are_shown_to_begin_with(self, viewer: PanelBoundsViewer) -> None:
        viewer._show_current()  # noqa: SLF001

        text, image = self._shown(viewer)
        assert "bounds on" in text
        assert image.getpixel(ON_THE_LS_INNER_EDGE) == GREEN

    def test_the_key_hides_them_and_shows_them_again(self, viewer: PanelBoundsViewer) -> None:
        assert viewer._on_key_down(None, 98, 0, TOGGLE_BOUNDS_KEY, [])  # noqa: SLF001

        text, image = self._shown(viewer)
        assert "bounds off" in text
        assert not has_colour(image, GREEN)
        assert not has_colour(image, BLUE)

        viewer._on_key_down(None, 98, 0, TOGGLE_BOUNDS_KEY, [])  # noqa: SLF001

        text, image = self._shown(viewer)
        assert "bounds on" in text
        assert image.getpixel(ON_THE_LS_BOX_ONLY) == BLUE

    def test_drawing_the_bounds_leaves_the_page_as_it_was(self, viewer: PanelBoundsViewer) -> None:
        viewer._show_current()  # noqa: SLF001
        viewer.toggle_bounds()

        assert not has_colour(self._shown(viewer)[1], GREEN)

    def test_another_key_is_left_to_the_viewer(self, viewer: PanelBoundsViewer) -> None:
        assert not viewer._on_key_down(None, 120, 0, "x", [])  # noqa: SLF001
        assert viewer.show_bounds
