"""Tests for when a page's panel bounds are recomputed and when they are left alone.

Panel bounds are expensive - Kumiko runs per page - so an existing file is normally
skipped, which is what makes a re-run over a whole volume cheap. `--force` exists for the
case that skip cannot serve: the bounds are already there but wrong, because the page was
re-restored or a hand-drawn override was added underneath them.

The failure worth guarding is the quiet one in each direction. A `--force` that did not
actually reach the per-page decision would silently do nothing and leave the bad bounds in
place; a default run that stopped skipping would recompute the whole library. So both are
asserted against a processor that records whether it was asked to do any work.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pytest
import typer
from barks_fantagraphics import comic_book_info as cbi
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE, Titles
from comic_utils.panel_override_files import PanelOverrideFiles
from loguru import logger

from barks_comic_building.restore.batch_panel_bounds import (
    PageBoundsOutcome,
    _get_page_pairs,
    _log_run_summary,
    get_page_panel_bounds,
    one_pager_for_title,
    one_pager_job,
    one_pagers_on_pages,
    parse_fanta_pages,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from barks_fantagraphics.comics_database import ComicsDatabase
    from comic_utils.panel_bounding_box_processor import BoundingBoxProcessor

# A valid segments payload: one panel filling a 100x200 page.
SEGMENT_INFO: dict[str, Any] = {
    "filename": "042_orig.jpg",
    "size": [100, 200],
    "numbering": "ltr",
    "gutters": [0, 0],
    "license": None,
    "panels": [[0, 0, 100, 200]],
    "overall_bounds": [0, 0, 99, 199],
}


class FakeBoundingBoxProcessor:
    """A Kumiko wrapper that records whether it was asked to do anything.

    Stands in for a `BoundingBoxProcessor`: only the two methods the per-page function
    calls are implemented, so the skip-or-recompute decision can be checked without
    running Kumiko.
    """

    def __init__(self, segment_info: dict[str, Any] = SEGMENT_INFO) -> None:
        self.kumiko_calls: list[Path] = []
        self.saved: list[Path] = []
        self._segment_info = segment_info

    def get_panels_segment_info_from_kumiko(
        self, srce_file: Path, _override_files: PanelOverrideFiles
    ) -> dict[str, Any]:
        self.kumiko_calls.append(srce_file)

        return self._segment_info

    def save_panels_segment_info(self, dest_file: Path, segment_info: dict[str, Any]) -> None:
        self.saved.append(dest_file)
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        dest_file.write_text(json.dumps(segment_info))


def as_processor(fake: FakeBoundingBoxProcessor) -> BoundingBoxProcessor:
    """Present the fake as the processor the per-page function is typed against."""
    return cast("BoundingBoxProcessor", fake)


class Page:
    """One page's source scan and its panel bounds file."""

    def __init__(self, tmp_path: Path) -> None:
        self.override_files = PanelOverrideFiles(tmp_path / "fixes" / "bounded", "042")
        self.srce_file = tmp_path / "restored" / "042.png"
        self.dest_file = tmp_path / "segments" / "042.json"
        self.srce_file.parent.mkdir(parents=True, exist_ok=True)
        self.srce_file.touch()

    def already_bounded(self, text: str = "stale bounds") -> None:
        """Put an existing panel bounds file in place, as an earlier run would leave it."""
        self.dest_file.parent.mkdir(parents=True, exist_ok=True)
        self.dest_file.write_text(text)

    def staged_from_home_volume(self) -> Path:
        """Replace the source scan with the symlink a staged collection page actually has.

        `barks-stage-one-pagers` links the home volume's restored png into the collection,
        falling back to its fixes jpg when that volume is not restored yet. Either way the
        collection's source scan is a link from the moment the page is staged.
        """
        home_file = self.srce_file.with_name("176.png")
        home_file.write_text("the home volume's page")
        self.srce_file.unlink()
        self.srce_file.symlink_to(home_file)

        return home_file


@pytest.fixture
def page(tmp_path: Path) -> Page:
    return Page(tmp_path)


def run(page: Page, processor: FakeBoundingBoxProcessor, *, force: bool) -> PageBoundsOutcome:
    """Run the per-page bounds step for one page."""
    return get_page_panel_bounds(
        as_processor(processor),
        page.override_files,
        page.srce_file,
        page.dest_file,
        force=force,
    )


class TestAPageWithNoBoundsYet:
    def test_the_bounds_are_computed(self, page: Page) -> None:
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=False)

        assert processor.kumiko_calls == [page.srce_file]
        assert processor.saved == [page.dest_file]

    def test_force_makes_no_difference(self, page: Page) -> None:
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=True)

        assert processor.kumiko_calls == [page.srce_file]


class TestAPageThatAlreadyHasBounds:
    def test_it_is_skipped_by_default(self, page: Page) -> None:
        # What keeps a re-run over a whole volume cheap.
        page.already_bounded()
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=False)

        assert processor.kumiko_calls == []
        assert processor.saved == []

    def test_the_existing_file_is_left_untouched_when_skipped(self, page: Page) -> None:
        page.already_bounded("do not overwrite me")

        run(page, FakeBoundingBoxProcessor(), force=False)

        assert page.dest_file.read_text() == "do not overwrite me"

    def test_force_recomputes_it(self, page: Page) -> None:
        # The case skipping cannot serve: the bounds exist but are wrong, because the page
        # was re-restored or an override was added under it.
        page.already_bounded()
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=True)

        assert processor.kumiko_calls == [page.srce_file]
        assert processor.saved == [page.dest_file]

    def test_force_overwrites_the_existing_file(self, page: Page) -> None:
        page.already_bounded("stale bounds")

        run(page, FakeBoundingBoxProcessor(), force=True)

        assert json.loads(page.dest_file.read_text()) == SEGMENT_INFO


class TestAPageStagedFromAnotherVolume:
    """A one-pager staged into a synthetic collection, whose dest file is a symlink.

    The page's real files live in its home volume; the collection only borrows them. So
    the bounds are that volume's to make, and computing them here writes through the link
    into another volume's file. That is not hypothetical - it happened to five pages.
    """

    def test_it_is_skipped_even_under_force(self, page: Page) -> None:
        home_file = page.dest_file.with_name("176.json")
        home_file.parent.mkdir(parents=True, exist_ok=True)
        home_file.write_text("the home volume's bounds, made with its own override")
        page.dest_file.symlink_to(home_file)
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=True)

        assert processor.kumiko_calls == []
        assert processor.saved == []

    def test_the_home_volumes_file_is_not_written_through(self, page: Page) -> None:
        home_file = page.dest_file.with_name("176.json")
        home_file.parent.mkdir(parents=True, exist_ok=True)
        home_file.write_text("do not write through me")
        page.dest_file.symlink_to(home_file)

        run(page, FakeBoundingBoxProcessor(), force=True)

        assert home_file.read_text() == "do not write through me"

    def test_a_dangling_link_is_not_written_through_either(self, page: Page) -> None:
        # Restaged since, or the home volume's file removed. Either way it is not this
        # run's page to make, and creating it here would populate another volume's tree.
        page.dest_file.parent.mkdir(parents=True, exist_ok=True)
        home_file = page.dest_file.with_name("gone.json")
        page.dest_file.symlink_to(home_file)
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=True)

        assert processor.kumiko_calls == []
        assert not home_file.exists()


class TestAPageStagedFromAnotherVolumeWithNoBoundsMadeYet:
    """The same one-pager, in the window before its home volume has any bounds at all.

    Staging only links an artifact that already exists, so there is no segments link to
    catch here - the dest file is simply absent, which reads exactly like an ordinary
    unbounded page. It is also the window someone is most likely to be in, because the
    missing bounds are what sent them to this command.

    The write would land in the collection's own tree rather than through a link, which
    makes it quieter than the case above rather than safer: the stager never links over a
    real file, so the collection would keep it whatever the home volume did later. The
    source scan is the signal that is already a link this early.
    """

    def test_it_is_skipped(self, page: Page) -> None:
        page.staged_from_home_volume()
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=False)

        assert processor.kumiko_calls == []
        assert processor.saved == []

    def test_force_does_not_override_the_skip(self, page: Page) -> None:
        page.staged_from_home_volume()
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=True)

        assert processor.kumiko_calls == []

    def test_no_bounds_file_is_left_behind_in_the_collection(self, page: Page) -> None:
        # The one the link check cannot make: nothing is written through, but a real file
        # in the collection's own segments dir would be just as wrong, and would outlive
        # the run.
        page.staged_from_home_volume()

        run(page, FakeBoundingBoxProcessor(), force=True)

        assert not page.dest_file.exists()


class TestAPageWithNoSourceScan:
    def test_nothing_is_computed(self, page: Page) -> None:
        page.srce_file.unlink()
        processor = FakeBoundingBoxProcessor()

        run(page, processor, force=True)

        assert processor.kumiko_calls == []

    def test_it_does_not_raise(self, page: Page) -> None:
        # Every page runs on a process pool, so one unreadable page is logged and the rest
        # of the volume carries on rather than the batch dying.
        page.srce_file.unlink()

        run(page, FakeBoundingBoxProcessor(), force=True)


@pytest.fixture
def error_log() -> Iterator[list[str]]:
    """Collect loguru ERROR messages emitted while a test runs."""
    messages: list[str] = []
    handler_id = logger.add(lambda msg: messages.append(str(msg)), level="ERROR")
    yield messages
    logger.remove(handler_id)


# Vol 10 p020's panels in kumiko's column-wise order; the reading order is 1,3,2,4.
UNSORTED_SEGMENT_INFO: dict[str, Any] = {
    **SEGMENT_INFO,
    "size": [2216, 3056],
    "panels": [[222, 194, 965, 511], [222, 731, 994, 780], [1189, 194, 885, 648]],
    "overall_bounds": [222, 194, 2073, 1510],
}


class TestInvalidBoundsAreStillWritten:
    """A faulty result is saved and shouted about, not dropped.

    The integrity checker is the gate. Dropping the file would turn one loud fault into a
    quiet "missing dest file" later, and would stall a whole-volume run on one page.
    """

    def test_unsorted_panels_are_saved_and_logged(self, page: Page, error_log: list[str]) -> None:
        processor = FakeBoundingBoxProcessor(UNSORTED_SEGMENT_INFO)

        run(page, processor, force=False)

        assert processor.saved == [page.dest_file]
        assert json.loads(page.dest_file.read_text()) == UNSORTED_SEGMENT_INFO
        assert any("not in reading order" in msg for msg in error_log)
        assert any("anyway" in msg for msg in error_log)

    def test_a_panel_order_override_makes_that_order_valid(
        self, page: Page, error_log: list[str]
    ) -> None:
        page.override_files.bounded_dir.mkdir(parents=True)
        page.override_files.panel_order_file.write_text("[1, 3, 2]")

        run(page, FakeBoundingBoxProcessor(UNSORTED_SEGMENT_INFO), force=False)

        assert error_log == []

    def test_overall_bounds_override_allows_a_mismatch(
        self, page: Page, error_log: list[str]
    ) -> None:
        info = {**SEGMENT_INFO, "overall_bounds": [0, 0, 50, 50]}
        run(page, FakeBoundingBoxProcessor(info), force=False)
        assert any("Overall bounds" in msg for msg in error_log)

        error_log.clear()
        page.override_files.bounded_dir.mkdir(parents=True)
        page.override_files.overall_bounds_file.touch()
        run(page, FakeBoundingBoxProcessor(info), force=True)
        assert error_log == []

    def test_a_clean_result_logs_no_errors(self, page: Page, error_log: list[str]) -> None:
        run(page, FakeBoundingBoxProcessor(), force=False)
        assert error_log == []


class TestEachPageReportsItsOutcome:
    """The return value is a page's only route to the run summary and the exit code.

    The batch driver runs pages in worker processes, so nothing else about a page's fate
    reaches the parent.
    """

    def test_a_fresh_page(self, page: Page) -> None:
        assert run(page, FakeBoundingBoxProcessor(), force=False) == PageBoundsOutcome.OK

    def test_an_already_bounded_page(self, page: Page) -> None:
        page.already_bounded()
        assert run(page, FakeBoundingBoxProcessor(), force=False) == PageBoundsOutcome.SKIPPED

    def test_a_staged_page(self, page: Page) -> None:
        page.staged_from_home_volume()
        assert run(page, FakeBoundingBoxProcessor(), force=False) == PageBoundsOutcome.SKIPPED

    def test_a_faulty_result(self, page: Page) -> None:
        outcome = run(page, FakeBoundingBoxProcessor(UNSORTED_SEGMENT_INFO), force=False)
        assert outcome == PageBoundsOutcome.SAVED_WITH_FAULTS
        assert outcome.is_error

    def test_a_missing_source_scan(self, page: Page, error_log: list[str]) -> None:
        page.srce_file.unlink()
        outcome = run(page, FakeBoundingBoxProcessor(), force=False)
        assert outcome == PageBoundsOutcome.FAILED
        assert outcome.is_error
        assert any("042.png" in msg for msg in error_log)


class TestTheRunSummary:
    def test_no_errors(self) -> None:
        messages: list[str] = []
        handler_id = logger.add(lambda msg: messages.append(str(msg)), level="SUCCESS")
        try:
            _log_run_summary(3, [])
        finally:
            logger.remove(handler_id)
        assert len(messages) == 1
        assert "All 3 pages" in messages[0]

    def test_skipped_pages_are_not_counted_as_bounded(self) -> None:
        """A re-run that found every page done used to say it had bounded them all."""
        messages: list[str] = []
        handler_id = logger.add(lambda msg: messages.append(str(msg)), level="SUCCESS")
        try:
            _log_run_summary(3, [], num_skipped=240)
        finally:
            logger.remove(handler_id)
        assert "All 3 pages" in messages[0]
        assert "240 skipped" in messages[0]

    @pytest.mark.parametrize("num_skipped", [0, 240])
    def test_a_run_that_bounded_nothing_is_not_a_success(self, num_skipped: int) -> None:
        records: list[tuple[str, str]] = []
        handler_id = logger.add(
            lambda msg: records.append((msg.record["level"].name, msg.record["message"])),
            level="INFO",
        )
        try:
            _log_run_summary(0, [], num_skipped=num_skipped)
        finally:
            logger.remove(handler_id)
        [(level, message)] = records
        assert level == "WARNING"
        assert message.startswith("No pages were bounded")
        assert ("240 skipped" in message) == bool(num_skipped)

    def test_lists_every_error_page(self, tmp_path: Path, error_log: list[str]) -> None:
        _log_run_summary(
            5,
            [
                (tmp_path / "b" / "007.json", PageBoundsOutcome.FAILED),
                (tmp_path / "a" / "003.json", PageBoundsOutcome.SAVED_WITH_FAULTS),
            ],
        )
        assert "2 of 5 pages had errors" in error_log[0]
        assert "saved_with_faults" in error_log[1]
        assert "003.json" in error_log[1]
        assert "failed" in error_log[2]
        assert "007.json" in error_log[2]


class TestTheFantaPageList:
    """`--fanta-page` picks pages out of the batch by their Fanta volume page number."""

    def test_no_list_means_every_page(self) -> None:
        assert parse_fanta_pages("") is None
        assert parse_fanta_pages("   ") is None

    def test_single_pages(self) -> None:
        assert parse_fanta_pages("202,205") == {"202", "205"}

    def test_pages_are_zero_padded_to_match_the_filenames(self) -> None:
        assert parse_fanta_pages("5") == {"005"}
        assert parse_fanta_pages("005") == {"005"}

    def test_a_range_is_inclusive_at_both_ends(self) -> None:
        assert parse_fanta_pages("210-214") == {"210", "211", "212", "213", "214"}

    def test_a_one_page_range(self) -> None:
        assert parse_fanta_pages("210-210") == {"210"}

    def test_ranges_and_singles_mix(self) -> None:
        assert parse_fanta_pages(" 202 , 210-212 ") == {"202", "210", "211", "212"}

    def test_overlapping_pages_are_asked_for_once(self) -> None:
        assert parse_fanta_pages("210-212,211,212-213") == {"210", "211", "212", "213"}

    @pytest.mark.parametrize("fanta_pages_str", ["abc", "202-abc", "202-", "202,205-203"])
    def test_a_malformed_list_is_rejected(self, fanta_pages_str: str) -> None:
        with pytest.raises(typer.BadParameter):
            parse_fanta_pages(fanta_pages_str)

    @pytest.mark.parametrize("fanta_pages_str", ["0", "-202", "202,0-3"])
    def test_a_page_that_cannot_exist_is_rejected(self, fanta_pages_str: str) -> None:
        """To `intspan`, "-202" is the page number -202, and zero is a fine page."""
        with pytest.raises(typer.BadParameter):
            parse_fanta_pages(fanta_pages_str)


class TestSelectingThePagesToBound:
    """Which source/segments pairs a page list leaves for the batch to work on."""

    @staticmethod
    def _files(tmp_path: Path, page_nums: list[str]) -> tuple[list[Any], list[Path]]:
        srce_files = [(tmp_path / "srce" / f"{num}.png", None) for num in page_nums]
        dest_files = [tmp_path / "segments" / f"{num}.json" for num in page_nums]
        return srce_files, dest_files

    def test_no_page_list_keeps_every_page(self, tmp_path: Path) -> None:
        srce_files, dest_files = self._files(tmp_path, ["001", "002", "003"])

        page_pairs = _get_page_pairs(srce_files, dest_files, None)

        assert [dest.stem for _, dest in page_pairs] == ["001", "002", "003"]

    def test_only_the_listed_pages_are_kept(self, tmp_path: Path) -> None:
        srce_files, dest_files = self._files(tmp_path, ["001", "002", "003"])

        page_pairs = _get_page_pairs(srce_files, dest_files, {"001", "003"})

        assert [dest.stem for _, dest in page_pairs] == ["001", "003"]

    def test_the_source_page_travels_with_its_segments_file(self, tmp_path: Path) -> None:
        srce_files, dest_files = self._files(tmp_path, ["001", "002"])

        page_pairs = _get_page_pairs(srce_files, dest_files, {"002"})

        assert page_pairs == [(tmp_path / "srce" / "002.png", tmp_path / "segments" / "002.json")]

    def test_a_page_in_no_title_leaves_nothing_to_do(self, tmp_path: Path) -> None:
        srce_files, dest_files = self._files(tmp_path, ["001", "002"])

        assert _get_page_pairs(srce_files, dest_files, {"999"}) == []


# One located one-pager, standing in for the real table so these tests do not move when
# a location is authored. `The Big Bobber` is the page the gap was found on: volume 20
# page 036, whose panel bounds could not be made anywhere.
ONE_PAGER = Titles.BIG_BOBBER_THE
ONE_PAGER_STR = ENUM_TO_STR_TITLE[ONE_PAGER]
ONE_PAGER_VOLUME = 20
ONE_PAGER_PAGE = "036"
ONE_PAGER_SLOT = "500"  # Its page in the collection, as the only one-pager located.


@pytest.fixture
def one_pager_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reduce the location table to the single one-pager these tests speak about."""
    monkeypatch.setattr(
        cbi, "ONE_PAGER_LOCATIONS", {ONE_PAGER: (ONE_PAGER_VOLUME, int(ONE_PAGER_PAGE), 2)}
    )


class FakeVolumeDirs:
    """The two volume directories a one-pager's job is built from, under `tmp_path`."""

    def __init__(self, tmp_path: Path) -> None:
        self._root = tmp_path

    def get_fantagraphics_restored_volume_image_dir(self, volume_num: int) -> Path:
        return self._root / "restored" / f"volume-{volume_num:02d}" / "images"

    def get_fantagraphics_panel_segments_volume_dir(self, volume_num: int) -> Path:
        # Deliberately not under the images subdirectory, as in the real database.
        return self._root / "panel-segments" / f"volume-{volume_num:02d}"

    def restore(self, volume: int = ONE_PAGER_VOLUME, page_str: str = ONE_PAGER_PAGE) -> Path:
        """Put the restored png there, as a volume that has been restored would have."""
        page = self.get_fantagraphics_restored_volume_image_dir(volume) / (page_str + ".png")
        page.parent.mkdir(parents=True, exist_ok=True)
        page.touch()

        return page


@pytest.fixture
def volume_dirs(tmp_path: Path) -> FakeVolumeDirs:
    return FakeVolumeDirs(tmp_path)


@pytest.mark.usefixtures("one_pager_table")
class TestSpottingAOnePager:
    """`--title` on a one-pager used to fail before reaching any of the work here."""

    def test_a_located_one_pager_is_spotted(self) -> None:
        assert one_pager_for_title(ONE_PAGER_STR) == ONE_PAGER

    def test_an_ordinary_title_is_not(self) -> None:
        assert one_pager_for_title("The Mines of King Solomon") is None

    def test_a_title_that_is_not_a_title_at_all_is_not(self) -> None:
        assert one_pager_for_title("Not A Title") is None
        assert one_pager_for_title("") is None

    def test_a_one_pager_with_no_authored_location_is_not(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A `_TODO` placeholder has no volume to bound anything in.
        monkeypatch.setattr(cbi, "ONE_PAGER_LOCATIONS", {ONE_PAGER: (0, 0, 0)})

        assert one_pager_for_title(ONE_PAGER_STR) is None


@pytest.mark.usefixtures("one_pager_table")
class TestWhichOnePagersAVolumeRunPicksUp:
    """Only the pages `--fanta-page` names - never a bare volume run."""

    def test_a_named_page_brings_its_one_pager_in(self) -> None:
        assert one_pagers_on_pages([ONE_PAGER_VOLUME], {ONE_PAGER_PAGE}) == [ONE_PAGER]

    def test_a_bare_volume_run_is_left_exactly_as_it_was(self) -> None:
        # The whole point of the choice: `--volume 20 --force` must not sweep up
        # one-pagers that are already bounded and were not asked for.
        assert one_pagers_on_pages([ONE_PAGER_VOLUME], None) == []

    def test_another_page_of_the_same_volume_does_not(self) -> None:
        assert one_pagers_on_pages([ONE_PAGER_VOLUME], {"007"}) == []

    def test_the_same_page_of_another_volume_does_not(self) -> None:
        assert one_pagers_on_pages([21], {ONE_PAGER_PAGE}) == []

    def test_a_title_run_brings_none_in(self) -> None:
        # No volumes were chosen, so there is no volume whose one-pagers could apply.
        assert one_pagers_on_pages([], {ONE_PAGER_PAGE}) == []


@pytest.mark.usefixtures("one_pager_table")
class TestTheOnePagersJob:
    def test_it_bounds_the_page_in_its_own_volume(self, volume_dirs: FakeVolumeDirs) -> None:
        # Its own volume, not the collection: `get_page_panel_bounds` refuses a linked
        # page, and this is the run that refusal points at.
        srce_file = volume_dirs.restore()
        volume_dirs.restore(cbi.ONE_PAGER_COLLECTION_VOLUME, ONE_PAGER_SLOT)

        job = one_pager_job(cast("ComicsDatabase", volume_dirs), ONE_PAGER)

        assert job is not None
        assert job.title == ONE_PAGER_STR
        assert job.volume == ONE_PAGER_VOLUME
        assert job.page_pairs == [
            (
                srce_file,
                volume_dirs.get_fantagraphics_panel_segments_volume_dir(ONE_PAGER_VOLUME)
                / f"{ONE_PAGER_PAGE}.json",
            )
        ]

    def test_a_page_restored_only_in_the_collection_is_bounded_there(
        self, volume_dirs: FakeVolumeDirs
    ) -> None:
        """Asked for as volume 20 page 36, which used to find nothing and report success."""
        srce_file = volume_dirs.restore(cbi.ONE_PAGER_COLLECTION_VOLUME, ONE_PAGER_SLOT)

        job = one_pager_job(cast("ComicsDatabase", volume_dirs), ONE_PAGER)

        assert job is not None
        assert job.title == ONE_PAGER_STR
        assert job.volume == cbi.ONE_PAGER_COLLECTION_VOLUME
        segments_dir = volume_dirs.get_fantagraphics_panel_segments_volume_dir(job.volume)
        assert job.page_pairs == [(srce_file, segments_dir / f"{ONE_PAGER_SLOT}.json")]

    def test_a_page_restored_nowhere_is_left_to_fail_in_its_own_volume(
        self, volume_dirs: FakeVolumeDirs
    ) -> None:
        # It was asked for, so it has to count as an error rather than vanish.
        job = one_pager_job(cast("ComicsDatabase", volume_dirs), ONE_PAGER)

        assert job is not None
        assert job.volume == ONE_PAGER_VOLUME
        [(srce_file, _dest_file)] = job.page_pairs
        assert not srce_file.exists()

    def test_a_placeholder_location_yields_no_job(
        self, monkeypatch: pytest.MonkeyPatch, volume_dirs: FakeVolumeDirs
    ) -> None:
        monkeypatch.setattr(cbi, "ONE_PAGER_LOCATIONS", {ONE_PAGER: (0, 0, 0)})

        assert one_pager_job(cast("ComicsDatabase", volume_dirs), ONE_PAGER) is None
