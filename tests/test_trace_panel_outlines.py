"""Tests for tracing a page's panel outlines into its outlines override.

The trace is checked on small drawn pages rather than on scans: an L-shaped panel with
another in its corner, and two panels either side of a slanted gutter, are the two shapes
a rectangle cannot hold and the reason the override exists.

The rest is about what must not be written. The override is the checked record of a
page's panels, so a trace with the wrong number of panels, and a second trace over a file
somebody may have edited, both have to stop short of it.
"""

# ruff: noqa: PLR2004

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
import typer
from comic_utils.panel_bounding_box_processor import BoundingBoxProcessor
from comic_utils.panel_override_files import PanelOverrideFiles
from comic_utils.panel_segmentation import get_outline_box, read_panel_outlines
from loguru import logger
from PIL import Image, ImageDraw

from barks_comic_building.restore import trace_panel_outlines as trace_module
from barks_comic_building.restore.batch_panel_bounds import TitlePages
from barks_comic_building.restore.trace_panel_outlines import (
    OutlinesNotWrittenError,
    PageFiles,
    find_page,
    format_outlines,
    get_traced_image_file,
    trace_panel_outlines,
    write_page_outlines,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from barks_fantagraphics.comics_database import ComicsDatabase

PAGE_SIZE = (400, 600)

# An L-shaped panel across the top and down the right, and a panel in its corner.
L_SHAPE = [(20, 20), (380, 20), (380, 280), (220, 280), (220, 140), (20, 140)]
IN_THE_CORNER = [(20, 160), (200, 160), (200, 280), (20, 280)]

# Two panels either side of a gutter that slants from the top right to the bottom left.
LEFT_OF_THE_SLANT = [(20, 320), (240, 320), (120, 580), (20, 580)]
RIGHT_OF_THE_SLANT = [(260, 320), (380, 320), (380, 580), (140, 580)]

# How far a traced point may be from the drawn one: the border's own width, and a bit.
NEAR = 4


def draw_page(*panels: list[tuple[int, int]]) -> Image.Image:
    """Return a page of white paper with each panel drawn as a bordered, coloured shape."""
    page = Image.new("RGB", PAGE_SIZE, "white")
    draw = ImageDraw.Draw(page)
    for panel in panels:
        draw.polygon(panel, fill=(170, 210, 230), outline="black", width=3)

    return page


def is_near(outline: list[list[int]], drawn: list[tuple[int, int]]) -> bool:
    """Return whether an outline has the drawn shape's corners, and only those."""
    return len(outline) == len(drawn) and all(
        any(abs(x - dx) <= NEAR and abs(y - dy) <= NEAR for x, y in outline) for dx, dy in drawn
    )


class Page:
    """A page on disk, and where its overrides go."""

    def __init__(self, tmp_path: Path, image: Image.Image) -> None:
        self.srce_file = tmp_path / "restored" / "062.png"
        self.srce_file.parent.mkdir()
        image.save(self.srce_file)
        self.override_files = PanelOverrideFiles(tmp_path / "fixes" / "bounded", "062")
        self.override_files.bounded_dir.mkdir(parents=True)

    @property
    def outlines_file(self) -> Path:
        return self.override_files.outlines_file


@pytest.fixture
def page(tmp_path: Path) -> Page:
    return Page(tmp_path, draw_page(L_SHAPE, IN_THE_CORNER))


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    """Collect loguru WARNING messages emitted while a test runs."""
    messages: list[str] = []
    handler_id = logger.add(lambda msg: messages.append(msg.record["message"]), level="WARNING")
    yield messages
    logger.remove(handler_id)


@pytest.fixture
def traced() -> Iterator[list[str]]:
    """Collect the loguru messages that say what was traced."""
    messages: list[str] = []
    handler_id = logger.add(
        lambda msg: messages.append(msg.record["message"]),
        level="INFO",
        filter=lambda record: record["message"].startswith("Traced"),
    )
    yield messages
    logger.remove(handler_id)


class TestTracePanelOutlines:
    def test_an_l_shaped_panel_keeps_its_shape_and_the_panel_in_its_corner(self) -> None:
        outlines = trace_panel_outlines(draw_page(L_SHAPE, IN_THE_CORNER))

        assert len(outlines) == 2
        assert is_near(outlines[0], L_SHAPE)
        assert is_near(outlines[1], IN_THE_CORNER)

    def test_panels_either_side_of_a_slanted_gutter_keep_their_slant(self) -> None:
        outlines = trace_panel_outlines(draw_page(RIGHT_OF_THE_SLANT, LEFT_OF_THE_SLANT))

        assert len(outlines) == 2
        assert is_near(outlines[0], LEFT_OF_THE_SLANT)
        assert is_near(outlines[1], RIGHT_OF_THE_SLANT)

    def test_the_outlines_come_in_reading_order(self) -> None:
        drawn = [RIGHT_OF_THE_SLANT, IN_THE_CORNER, LEFT_OF_THE_SLANT, L_SHAPE]

        outlines = trace_panel_outlines(draw_page(*drawn))

        in_order = [L_SHAPE, IN_THE_CORNER, LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT]
        assert len(outlines) == 4
        assert all(is_near(o, d) for o, d in zip(outlines, in_order, strict=True))

    def test_a_drawing_across_a_gutter_joins_the_two_panels(self) -> None:
        page = draw_page(L_SHAPE, IN_THE_CORNER)
        ImageDraw.Draw(page).line([(100, 130), (100, 170)], fill="black", width=5)

        outlines = trace_panel_outlines(page)

        # One shape with both panels in it: the whole of the L, and the corner's left edge.
        assert len(outlines) == 1
        assert get_outline_box(outlines[0])[2] > 350

    def test_what_is_too_small_to_be_a_panel_is_left_out(self) -> None:
        lettering = [(30, 300), (60, 300), (60, 590), (30, 590)]  # Tall, but too narrow.
        caption = [(100, 300), (380, 300), (380, 350), (100, 350)]  # Wide, but too short.

        outlines = trace_panel_outlines(draw_page(IN_THE_CORNER, lettering, caption))

        assert len(outlines) == 1
        assert is_near(outlines[0], IN_THE_CORNER)

    def test_a_blank_page_has_no_outlines(self) -> None:
        assert trace_panel_outlines(Image.new("RGB", PAGE_SIZE, "white")) == []

    def test_a_page_with_transparency_traces_as_the_same_page_without(self) -> None:
        opaque = draw_page(L_SHAPE, IN_THE_CORNER)

        assert trace_panel_outlines(opaque.convert("RGBA")) == trace_panel_outlines(opaque)


class TestFormatOutlines:
    def test_it_is_json_the_bounding_run_can_read(self, tmp_path: Path) -> None:
        outlines = [[[0, 0], [9, 0], [9, 9]], [[20, 0], [29, 0], [29, 9], [20, 9]]]
        file = tmp_path / "062-outlines.json"

        file.write_text(format_outlines(outlines))

        assert read_panel_outlines(file) == outlines

    def test_each_panel_has_a_line_of_its_own(self) -> None:
        outlines = [[[0, 0], [9, 0], [9, 9]], [[20, 0], [29, 0], [29, 9], [20, 9]]]

        assert format_outlines(outlines) == (
            "[\n    [[0, 0], [9, 0], [9, 9]],\n    [[20, 0], [29, 0], [29, 9], [20, 9]]\n]\n"
        )


class TestWritePageOutlines:
    def test_the_override_is_written_and_the_outlines_returned(self, page: Page) -> None:
        outlines = write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert read_panel_outlines(page.outlines_file) == outlines
        assert is_near(outlines[0], L_SHAPE)

    def test_the_bounded_directory_is_made_if_the_volume_has_none(self, page: Page) -> None:
        page.override_files.bounded_dir.rmdir()

        write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert page.outlines_file.is_file()

    @pytest.mark.parametrize(
        ("expected_panels", "hint"),
        [
            pytest.param(3, "Fewer usually means", id="fewer than expected"),
            pytest.param(1, "More usually means", id="more than expected"),
        ],
    )
    def test_the_wrong_number_of_panels_writes_nothing(
        self, page: Page, expected_panels: int, hint: str
    ) -> None:
        with pytest.raises(OutlinesNotWrittenError, match="Found 2 outlines") as error:
            write_page_outlines(
                page.srce_file, page.override_files, expected_panels=expected_panels
            )

        assert hint in str(error.value)
        assert "1: 6 points" in str(error.value)
        assert not page.outlines_file.exists()

    def test_an_override_already_there_is_not_replaced(self, page: Page) -> None:
        page.outlines_file.write_text("edited by hand")

        with pytest.raises(OutlinesNotWrittenError, match="--force"):
            write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert page.outlines_file.read_text() == "edited by hand"

    def test_force_replaces_an_override_already_there(self, page: Page) -> None:
        page.outlines_file.write_text("edited by hand")

        outlines = write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, force=True
        )

        assert read_panel_outlines(page.outlines_file) == outlines

    def test_a_dry_run_writes_nothing(self, page: Page) -> None:
        outlines = write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, dry_run=True
        )

        assert len(outlines) == 2
        assert not page.outlines_file.exists()

    def test_a_dry_run_does_not_mind_an_override_already_there(self, page: Page) -> None:
        page.outlines_file.write_text("edited by hand")

        write_page_outlines(page.srce_file, page.override_files, expected_panels=2, dry_run=True)

        assert page.outlines_file.read_text() == "edited by hand"

    def test_a_painted_copy_is_traced_in_place_of_the_page(
        self, tmp_path: Path, page: Page
    ) -> None:
        painted = tmp_path / "painted.png"
        draw_page(LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT).save(painted)

        outlines = write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=painted
        )

        assert is_near(outlines[0], LEFT_OF_THE_SLANT)

    def test_the_log_names_the_painted_copy_that_was_traced(
        self, tmp_path: Path, page: Page, traced: list[str]
    ) -> None:
        # Tracing volume 9 page 076 from a copy logged that the page itself was traced.
        painted = tmp_path / "painted.png"
        draw_page(LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT).save(painted)

        write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=painted
        )

        assert len(traced) == 1
        assert f'on the copy "{painted}"' in traced[0]

    def test_the_log_names_the_page_when_the_page_was_traced(
        self, page: Page, traced: list[str]
    ) -> None:
        write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert len(traced) == 1
        assert "copy" not in traced[0]

    def test_a_painted_copy_is_kept_beside_the_outlines(self, tmp_path: Path, page: Page) -> None:
        painted = tmp_path / "painted.jpg"
        draw_page(LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT).save(painted)

        write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=painted
        )

        kept = get_traced_image_file(page.override_files)
        assert kept == page.override_files.bounded_dir / "062-outlines-traced.png"
        with Image.open(kept) as image:
            assert (image.format, image.size) == ("PNG", PAGE_SIZE)

    def test_the_kept_copy_is_traced_when_the_page_is_traced_again(
        self, tmp_path: Path, page: Page, traced: list[str]
    ) -> None:
        # The page itself is an L and a panel in its corner; only the copy has the slant.
        painted = tmp_path / "painted.png"
        draw_page(LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT).save(painted)
        first = write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=painted
        )
        painted.unlink()

        again = write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, force=True
        )

        assert again == first
        assert "on the copy kept from its last trace" in traced[-1]

    def test_a_new_painted_copy_replaces_the_kept_one(self, tmp_path: Path, page: Page) -> None:
        first, second = tmp_path / "first.png", tmp_path / "second.png"
        draw_page(LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT).save(first)
        draw_page(L_SHAPE, IN_THE_CORNER).save(second)
        write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=first
        )

        write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=second, force=True
        )

        kept = get_traced_image_file(page.override_files)
        assert is_near(trace_panel_outlines(Image.open(kept))[0], L_SHAPE)

    def test_a_page_traced_as_it_is_keeps_no_copy(self, page: Page) -> None:
        write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert not get_traced_image_file(page.override_files).exists()

    def test_nothing_is_kept_when_nothing_is_written(self, tmp_path: Path, page: Page) -> None:
        painted = tmp_path / "painted.png"
        draw_page(LEFT_OF_THE_SLANT, RIGHT_OF_THE_SLANT).save(painted)

        write_page_outlines(
            page.srce_file, page.override_files, expected_panels=2, image_file=painted, dry_run=True
        )
        with pytest.raises(OutlinesNotWrittenError, match="Found 2 outlines"):
            write_page_outlines(
                page.srce_file, page.override_files, expected_panels=3, image_file=painted
            )

        assert not get_traced_image_file(page.override_files).exists()

    def test_a_kept_copy_of_another_size_is_refused(self, page: Page) -> None:
        # The page was restored again at another size: its copy no longer fits it.
        Image.new("RGB", (200, 300), "white").save(get_traced_image_file(page.override_files))

        with pytest.raises(OutlinesNotWrittenError, match="200x300 and the page is 400x600"):
            write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

    def test_a_painted_copy_of_another_size_is_refused(self, tmp_path: Path, page: Page) -> None:
        painted = tmp_path / "painted.png"
        Image.new("RGB", (200, 300), "white").save(painted)

        with pytest.raises(OutlinesNotWrittenError, match="200x300 and the page is 400x600"):
            write_page_outlines(
                page.srce_file, page.override_files, expected_panels=2, image_file=painted
            )

    def test_a_painted_copy_that_is_not_there_is_refused(self, tmp_path: Path, page: Page) -> None:
        with pytest.raises(OutlinesNotWrittenError, match="Could not find the image"):
            write_page_outlines(
                page.srce_file,
                page.override_files,
                expected_panels=2,
                image_file=tmp_path / "no-such.png",
            )

    def test_a_page_that_is_not_there_is_refused(self, page: Page) -> None:
        page.srce_file.unlink()

        with pytest.raises(OutlinesNotWrittenError, match="Could not find the page"):
            write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

    def test_a_page_linked_from_another_volume_is_refused(self, page: Page) -> None:
        home_file = page.srce_file.with_name("176.png")
        page.srce_file.rename(home_file)
        page.srce_file.symlink_to(home_file)

        with pytest.raises(OutlinesNotWrittenError, match="linked from another volume"):
            write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert not page.outlines_file.exists()

    def test_a_bounds_override_beside_it_is_warned_about(
        self, page: Page, warnings: list[str]
    ) -> None:
        page.override_files.bounds_file.touch()

        write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert len(warnings) == 1
        assert "cannot have both" in warnings[0]

    def test_no_warning_without_a_bounds_override(self, page: Page, warnings: list[str]) -> None:
        write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        assert warnings == []

    def test_the_bounding_run_reads_what_was_written(self, tmp_path: Path, page: Page) -> None:
        """The two halves meet: the override this writes is the one the processor reads."""
        outlines = write_page_outlines(page.srce_file, page.override_files, expected_panels=2)

        processor = BoundingBoxProcessor(tmp_path / "work", tmp_path / "building")
        info = processor.get_panels_segment_info_from_kumiko(page.srce_file, page.override_files)

        assert info["size"] == list(PAGE_SIZE)
        assert info["outlines"] == outlines
        assert info["panels"] == [get_outline_box(outline) for outline in outlines]


class FakeDatabase:
    """Stands in for the comics database: only where a page's overrides go is asked."""

    def __init__(self, bounded_dir: Path) -> None:
        self._bounded_dir = bounded_dir

    def get_panel_override_files(self, volume: int, page: int) -> PanelOverrideFiles:
        return PanelOverrideFiles(self._bounded_dir / str(volume), f"{page:03d}")


class TestFindPage:
    @staticmethod
    def _find(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, jobs: list[TitlePages]) -> PageFiles:
        monkeypatch.setattr(trace_module, "get_titles_to_process", lambda *_args: jobs)
        database = cast("ComicsDatabase", FakeDatabase(tmp_path))

        return find_page(database, ["A Title"], 22, "062")

    def test_the_page_and_its_overrides_are_those_of_the_bounding_run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        srce, dest = tmp_path / "restored" / "062.png", tmp_path / "segments" / "062.json"

        files = self._find(monkeypatch, tmp_path, [TitlePages("A Title", 22, [(srce, dest)])])

        assert files.srce_file == srce
        assert files.override_files == PanelOverrideFiles(tmp_path / "22", "062")
        assert files.segments_file == dest

    def test_a_one_pager_restored_in_the_collection_has_its_segments_there(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Asked for as Vol. 22 page 062, but its files are the collection's.
        srce, dest = tmp_path / "restored" / "606.png", tmp_path / "vol-1" / "606.json"

        files = self._find(monkeypatch, tmp_path, [TitlePages("A One-Pager", 1, [(srce, dest)])])

        assert files.srce_file == srce
        assert files.segments_file == dest

    def test_a_one_pager_its_story_also_owns_is_one_page(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        srce, dest = tmp_path / "restored" / "062.png", tmp_path / "segments" / "062.json"
        jobs = [
            TitlePages("A Story", 22, [(srce, dest)]),
            TitlePages("A One-Pager", 22, [(srce, dest)]),
        ]

        assert self._find(monkeypatch, tmp_path, jobs).srce_file == srce

    def test_two_different_pages_are_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        dest = tmp_path / "segments" / "062.json"
        jobs = [
            TitlePages("A Story", 22, [(tmp_path / "a" / "062.png", dest)]),
            TitlePages("Another", 22, [(tmp_path / "b" / "062.png", dest)]),
        ]

        with pytest.raises(typer.BadParameter, match="is 2 pages"):
            self._find(monkeypatch, tmp_path, jobs)
