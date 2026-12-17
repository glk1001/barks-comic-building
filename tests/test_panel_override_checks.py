"""Tests for the checks on hand-made panel overrides.

Both mistakes they look for are a wrong page number typed into a file name, and neither
shows: an override nothing reads looks like a segmenter that ignored it, and one drawn on
another page is used, giving its page panels that fit a different picture.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from barks_fantagraphics import comic_book_info as cbi
from barks_fantagraphics.barks_titles import Titles
from PIL import Image, ImageDraw

from barks_comic_building.build.panel_override_checks import (
    find_bad_outlines,
    find_overrides_of_another_page,
    find_unread_overrides,
    get_override_page,
)

if TYPE_CHECKING:
    from pathlib import Path

READ_PAGES = frozenset({"036", "042"})


@pytest.fixture(autouse=True)
def _one_pager_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """Locate one one-pager, so that collection page 500 is volume 27 page 36."""
    monkeypatch.setattr(cbi, "ONE_PAGER_LOCATIONS", {Titles.SMALL_FRYERS: (27, 36, 0)})


class TestTheNamesAnOverrideMayHave:
    @pytest.mark.parametrize(
        "name",
        ["042.jpg", "042-overall-bounds-only.jpg", "042-panel-order.json", "042-outlines.json"],
    )
    def test_each_kind_gives_its_page(self, tmp_path: Path, name: str) -> None:
        assert get_override_page(tmp_path / name) == "042"

    @pytest.mark.parametrize("name", ["042.png", "42.jpg", "042-old.jpg", "042.json", "notes.txt"])
    def test_any_other_name_gives_none(self, tmp_path: Path, name: str) -> None:
        assert get_override_page(tmp_path / name) is None


class TestOverridesNothingReads:
    @pytest.mark.parametrize(
        "name", ["036.jpg", "042-overall-bounds-only.jpg", "042-outlines.json"]
    )
    def test_one_of_a_panel_page_is_fine(self, tmp_path: Path, name: str) -> None:
        assert find_unread_overrides(27, [tmp_path / name], READ_PAGES) == []

    def test_one_of_a_page_in_no_title_is_found(self, tmp_path: Path) -> None:
        [finding] = find_unread_overrides(27, [tmp_path / "099.jpg"], READ_PAGES)

        assert "page 099" in finding.fault

    def test_one_with_a_name_no_tool_looks_for_is_found(self, tmp_path: Path) -> None:
        [finding] = find_unread_overrides(27, [tmp_path / "042-old.jpg"], READ_PAGES)

        assert "not named" in finding.fault

    @pytest.mark.parametrize(
        ("name", "home_name"),
        [
            ("500.jpg", "036.jpg"),
            ("500-overall-bounds-only.jpg", "036-overall-bounds-only.jpg"),
        ],
    )
    def test_one_under_a_collection_page_is_sent_to_the_one_pagers_own(
        self, tmp_path: Path, name: str, home_name: str
    ) -> None:
        # 500 is a page of a title - the collection - so being in a title is not enough.
        [finding] = find_unread_overrides(1, [tmp_path / name], READ_PAGES | {"500"})

        assert "volume 27" in finding.advice
        assert f'"{home_name}"' in finding.advice


def draw_page(path: Path, box: tuple[int, int, int, int], painted_out: int = 0) -> Path:
    """Draw a page as a dark box on white, with the box's first `painted_out` rows blanked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (640, 640), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle(box, fill="navy")
    if painted_out:
        draw.rectangle((0, 0, 640, painted_out), fill="white")
    image.save(path)
    return path


LEFT = (40, 40, 280, 600)
RIGHT = (360, 40, 600, 600)


class TestOutlinesThatStopAPageBeingBounded:
    @staticmethod
    def _outlines(bounded_dir: Path, text: str = "[[[0, 0], [9, 0], [9, 9]]]") -> Path:
        file = bounded_dir / "042-outlines.json"
        file.write_text(text)
        return file

    def test_a_list_of_outlines_on_its_own_is_fine(self, tmp_path: Path) -> None:
        assert find_bad_outlines([self._outlines(tmp_path)]) == []

    @pytest.mark.parametrize(
        "text",
        [
            pytest.param('{"panels": 5}', id="the count the first design kept"),
            pytest.param("[[[0, 0], [9, 0]]]", id="an outline of two points"),
            pytest.param("[[[0, 0], [9, 0], [9, 9]]", id="not json"),
        ],
    )
    def test_one_that_is_not_a_list_of_outlines_is_found(self, tmp_path: Path, text: str) -> None:
        file = self._outlines(tmp_path, text)

        [finding] = find_bad_outlines([file])

        assert finding.file == file
        assert "cannot be read as a list of outlines" in finding.fault

    def test_one_beside_a_bounds_override_of_its_page_is_found(self, tmp_path: Path) -> None:
        file = self._outlines(tmp_path)

        [finding] = find_bad_outlines([tmp_path / "042.jpg", file])

        assert finding.file == file
        assert '"042.jpg"' in finding.fault

    @pytest.mark.parametrize(
        "name", ["043.jpg", "042-overall-bounds-only.jpg", "042-panel-order.json"]
    )
    def test_any_other_override_beside_it_is_fine(self, tmp_path: Path, name: str) -> None:
        assert find_bad_outlines([tmp_path / name, self._outlines(tmp_path)]) == []

    def test_the_copy_the_outlines_were_traced_on_is_fine_beside_them(self, tmp_path: Path) -> None:
        copy = tmp_path / "042-outlines-traced.png"

        assert find_bad_outlines([self._outlines(tmp_path), copy]) == []
        assert get_override_page(copy) == "042"

    def test_a_traced_copy_with_no_outlines_is_found(self, tmp_path: Path) -> None:
        copy = tmp_path / "042-outlines-traced.png"

        # Another page's outlines are not this page's.
        other_page = tmp_path / "043-outlines.json"
        other_page.write_text("[[[0, 0], [9, 0], [9, 9]]]")

        [finding] = find_bad_outlines([copy, other_page])

        assert finding.file == copy
        assert "the page has no outlines" in finding.fault

    def test_only_outlines_are_read(self, tmp_path: Path) -> None:
        order = tmp_path / "042-panel-order.json"
        order.write_text("not outlines, and not this check's to read")

        assert find_bad_outlines([order, tmp_path / "042.jpg"]) == []


class TestOverridesOfAnotherPage:
    @pytest.fixture
    def scans(self, tmp_path: Path) -> dict[str, Path]:
        return {
            "036": draw_page(tmp_path / "scans" / "036.jpg", LEFT),
            "042": draw_page(tmp_path / "scans" / "042.jpg", RIGHT),
        }

    def test_one_of_its_own_page_is_fine(self, tmp_path: Path, scans: dict[str, Path]) -> None:
        override = draw_page(tmp_path / "036.jpg", LEFT)

        assert find_overrides_of_another_page([override], scans) == []

    def test_one_drawn_on_another_page_is_found(
        self, tmp_path: Path, scans: dict[str, Path]
    ) -> None:
        override = draw_page(tmp_path / "036.jpg", RIGHT)

        [finding] = find_overrides_of_another_page([override], scans)

        assert finding.file == override
        assert "looks like page 042" in finding.fault

    def test_one_painted_over_heavily_is_still_its_own_page(
        self, tmp_path: Path, scans: dict[str, Path]
    ) -> None:
        override = draw_page(tmp_path / "036.jpg", LEFT, painted_out=450)

        assert find_overrides_of_another_page([override], scans) == []

    def test_one_of_a_page_with_no_scan_is_not_compared(
        self, tmp_path: Path, scans: dict[str, Path]
    ) -> None:
        override = draw_page(tmp_path / "099.jpg", RIGHT)

        assert find_overrides_of_another_page([override], scans) == []

    def test_an_unreadable_one_is_a_finding(self, tmp_path: Path, scans: dict[str, Path]) -> None:
        override = tmp_path / "036.jpg"
        override.write_bytes(b"not a jpg")

        [finding] = find_overrides_of_another_page([override], scans)

        assert "cannot be read" in finding.fault
