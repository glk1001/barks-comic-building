"""Giving a page outlines: how its panels changed, and what then has to be run."""

# ruff: noqa: PLR2004

import csv
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE
from barks_fantagraphics.comic_book_info import (
    ONE_PAGER_COLLECTION_VOLUME,
    get_located_one_pagers,
    get_one_pager_collection_slot,
    get_one_pager_fanta_vol_and_page,
)
from comic_utils.panel_override_files import PanelOverrideFiles
from comic_utils.panel_segmentation import (
    get_outline_box,
    order_panel_outlines,
    read_panel_order_override,
)
from PIL import Image, ImageDraw

from barks_comic_building.restore import outline_page as outline_module
from barks_comic_building.restore.outline_page import (
    SKIPPABLE_STEPS,
    STEP_BUILD,
    STEP_JEV,
    STEP_SEARCH,
    STEP_SYNC,
    STEP_TAGS,
    STEP_WIKI,
    OutlinedPage,
    Repos,
    Step,
    StillOwed,
    TaggedPage,
    count_panels_without_scores,
    find_out_of_step_pages,
    get_before_file,
    get_follow_through_override,
    get_follow_through_steps,
    get_panel_changes,
    get_still_to_do,
    get_tagged_page,
    get_tags_changes,
    is_on_outline_list,
    keep_before_copy,
    run_steps,
    take_off_outline_list,
)
from barks_comic_building.restore.outline_survey import (
    BY_VOLUME_LIST_FILE,
    LIST_COLUMNS,
    RANKED_LIST_FILE,
    read_list,
)

if TYPE_CHECKING:
    from barks_fantagraphics.comics_database import ComicsDatabase

# A page of two rows. Its bottom row was read as two panels: an L-shaped one, whose box
# holds an inset, and the panel to its right.
TOP = [100, 100, 1700, 600]
BOTTOM_L = [100, 800, 1000, 600]
BOTTOM_RIGHT = [1200, 800, 600, 600]
INSET = [800, 800, 300, 250]

# Another page: the segmenter cut the wide bottom panel in two.
LEFT_PIECE = [100, 800, 1000, 600]
RIGHT_PIECE = [1150, 800, 650, 600]
WHOLE = [100, 798, 1700, 604]


class TestGetPanelChanges:
    def test_boxes_that_only_moved(self) -> None:
        moved = [[102, 99, 1696, 603], [101, 802, 998, 597], [1203, 800, 596, 600]]

        changes = get_panel_changes([TOP, BOTTOM_L, BOTTOM_RIGHT], moved)

        assert changes.moves == "1>1 2>2 3>3"
        assert not changes.is_renumbered
        assert changes.describe() == "All 3 panels kept their numbers; only their boxes moved."

    def test_a_gained_panel_renumbers_the_ones_after_it(self) -> None:
        changes = get_panel_changes(
            [TOP, BOTTOM_L, BOTTOM_RIGHT], [TOP, BOTTOM_L, INSET, BOTTOM_RIGHT]
        )

        assert changes.moves == "1>1 2>2 new>3 3>4"
        assert changes.gained == (3,)
        assert changes.has_new_numbers
        assert changes.is_renumbered
        assert changes.describe() == "3 -> 4 panels: 1>1 2>2 new>3 3>4. New: 3."

    def test_a_gained_last_panel_is_still_a_renumbering(self) -> None:
        # No old panel has a new number, but the page's groups may belong to the new one.
        changes = get_panel_changes([TOP, BOTTOM_L], [TOP, BOTTOM_L, BOTTOM_RIGHT])

        assert not changes.has_new_numbers
        assert changes.is_renumbered

    def test_a_split_panel_made_whole(self) -> None:
        changes = get_panel_changes([TOP, LEFT_PIECE, RIGHT_PIECE], [TOP, WHOLE])

        assert changes.moves == "1>1 2>2 3>part of 2"
        assert changes.merged == (3,)
        assert changes.lost == ()
        assert changes.is_renumbered
        assert "Now pieces of a whole panel: old 3." in changes.describe()

    def test_a_lost_panel_is_said_loudly(self) -> None:
        changes = get_panel_changes([TOP, BOTTOM_L, BOTTOM_RIGHT], [TOP, BOTTOM_L])

        assert changes.moves == "1>1 2>2 3>nothing"
        assert changes.lost == (3,)
        assert "GONE: old 3." in changes.describe()
        assert "check the outlines" in changes.describe()

    def test_a_panel_named_to_be_dropped_is_not_said_to_be_lost(self) -> None:
        changes = get_panel_changes([TOP, BOTTOM_L, BOTTOM_RIGHT], [TOP])

        assert "Dropped: old 3." in changes.describe({3})
        assert "GONE: old 2." in changes.describe({3})
        assert "GONE" not in changes.describe({2, 3})


@pytest.fixture
def repos(tmp_path: Path) -> Repos:
    """Return four repositories side by side, as they are kept."""
    found = Repos.beside(tmp_path / "barks-comic-building")
    for repo in (found.own, found.ocr, found.reader, found.wiki):
        repo.mkdir()
    return found


def _steps(  # noqa: PLR0913 -- the options of the function under test.
    repos: Repos,
    *,
    is_renumbered: bool | None = True,
    jev: bool = False,
    search_index: bool = False,
    figures_checked: bool = False,
    skip: frozenset[str] = frozenset(),
    jev_held_for: tuple[str, ...] = (),
    drop_panels: frozenset[int] = frozenset(),
) -> list[Step]:
    return get_follow_through_steps(
        9,
        "076",
        "Vacation Time",
        repos,
        is_renumbered=is_renumbered,
        jev=jev,
        search_index=search_index,
        figures_checked=figures_checked,
        skip=skip,
        jev_held_for=jev_held_for,
        drop_panels=drop_panels,
    )


def _to_run(steps: list[Step]) -> list[str]:
    return [step.name for step in steps if not step.skipped_because]


class TestGetFollowThroughSteps:
    def test_the_steps_are_in_the_order_they_depend_on_each_other(self, repos: Repos) -> None:
        names = [step.name for step in _steps(repos)]

        # The quick steps that can stop the rest come before the slow ones.
        assert names == [
            STEP_TAGS,
            STEP_WIKI,
            STEP_SYNC,
            STEP_BUILD,
            STEP_SEARCH,
            STEP_JEV,
            STEP_JEV,
        ]

    def test_jev_is_billed_and_not_run_unless_asked_for(self, repos: Repos) -> None:
        assert STEP_JEV not in _to_run(_steps(repos))
        assert _to_run(_steps(repos, jev=True)).count(STEP_JEV) == 2

        not_run = [step for step in _steps(repos) if step.name == STEP_JEV]
        assert all("billed" in step.skipped_because for step in not_run)

    def test_jev_is_held_back_while_another_page_of_the_title_is_out_of_step(
        self, repos: Repos
    ) -> None:
        steps = _steps(repos, jev=True, jev_held_for=("074", "081"))

        not_run = [step for step in steps if step.name == STEP_JEV]
        assert len(not_run) == 2
        assert all(step.skipped_because.startswith("held back") for step in not_run)
        assert all("074, 081" in step.skipped_because for step in not_run)
        # Everything else runs as it would.
        assert _to_run(steps) == _to_run(_steps(repos))

    def test_jev_not_asked_for_is_not_run_for_that_reason_alone(self, repos: Repos) -> None:
        not_run = [s for s in _steps(repos, jev_held_for=("074",)) if s.name == STEP_JEV]

        assert all("billed" in step.skipped_because for step in not_run)

    def test_each_command_names_the_one_page(self, repos: Repos) -> None:
        by_name = {step.name: step for step in _steps(repos)}

        tags = by_name[STEP_TAGS]
        assert tags.argv[-7:] == (
            "rebox",
            "--volume",
            "9",
            "--page",
            "76",
            "--write",
            "--renumber",
        )
        assert tags.cwd == repos.ocr
        assert by_name[STEP_BUILD].argv[-2:] == ("--title", "Vacation Time")
        assert by_name[STEP_BUILD].cwd == repos.own

    def test_the_tags_step_can_report_without_writing(self, repos: Repos) -> None:
        tags = next(step for step in _steps(repos) if step.name == STEP_TAGS)

        assert tags.preview_argv == tags.argv[:-2]
        assert "--write" not in tags.preview_argv

    def test_the_tags_step_is_told_which_panels_to_drop(self, repos: Repos) -> None:
        tags = next(s for s in _steps(repos, drop_panels=frozenset({8, 7})) if s.name == STEP_TAGS)

        for argv in (tags.argv, tags.preview_argv):
            assert argv[argv.index("--drop-panels") + 1] == "7,8"
        assert not any("--drop-panels" in step.argv for step in _steps(repos))

    def test_jev_is_asked_about_the_page_and_not_its_whole_title(self, repos: Repos) -> None:
        jev_steps = [step for step in _steps(repos, jev=True) if step.name == STEP_JEV]

        assert [step.argv[4] for step in jev_steps] == [
            "barks-ocr-panel-tags",
            "barks-ocr-panel-things",
        ]
        for step in jev_steps:
            assert step.argv[-5:] == ("--title", "Vacation Time", "--page", "76", "--force")

    def test_the_wiki_index_runs_in_the_wiki_with_the_readers_environment(
        self, repos: Repos
    ) -> None:
        wiki = next(step for step in _steps(repos) if step.name == STEP_WIKI)

        assert wiki.cwd == repos.wiki
        assert wiki.argv[:4] == ("uv", "run", "--project", str(repos.reader))

    def test_the_wiki_index_stops_for_renumbered_figures_until_they_are_checked(
        self, repos: Repos
    ) -> None:
        stops = next(step for step in _steps(repos) if step.name == STEP_WIKI)
        goes_on = next(
            step for step in _steps(repos, figures_checked=True) if step.name == STEP_WIKI
        )

        assert "--renumbered-ok" not in stops.argv
        assert goes_on.argv == (*stops.argv, "--renumbered-ok")

    def test_the_search_index_is_built_from_entities_tagged_again(self, repos: Repos) -> None:
        # Renumbered panels move group ids, and the build refuses entities tagged by the
        # old ones.
        search = next(
            step
            for step in _steps(repos, is_renumbered=True, search_index=True)
            if step.name == STEP_SEARCH
        )

        assert search.argv == ("just", "create-index", "--tag")
        assert search.cwd == repos.ocr

    def test_the_search_index_is_not_rebuilt_unless_asked_for(self, repos: Repos) -> None:
        # It takes minutes, and one rebuild serves any number of pages.
        for renumbered in (True, False, None):
            assert STEP_SEARCH not in _to_run(_steps(repos, is_renumbered=renumbered))

    def test_a_renumbered_page_says_the_search_index_is_owed(self, repos: Repos) -> None:
        renumbered = next(
            step for step in _steps(repos, is_renumbered=True) if step.name == STEP_SEARCH
        )
        not_renumbered = next(
            step for step in _steps(repos, is_renumbered=False) if step.name == STEP_SEARCH
        )

        assert "--search-index" in renumbered.skipped_because
        assert "just create-index --tag" in renumbered.skipped_because
        assert not_renumbered.skipped_because == "no panel was renumbered"

    def test_the_search_index_is_not_rebuilt_on_a_guess(self, repos: Repos) -> None:
        unknown = next(
            step for step in _steps(repos, is_renumbered=None) if step.name == STEP_SEARCH
        )

        assert "not known" in unknown.skipped_because
        assert "--search-index" in unknown.skipped_because

    def test_the_search_index_can_be_asked_for(self, repos: Repos) -> None:
        for renumbered in (True, False, None):
            steps = _steps(repos, is_renumbered=renumbered, search_index=True)
            assert STEP_SEARCH in _to_run(steps)

    def test_a_skipped_step_is_listed_and_not_run(self, repos: Repos) -> None:
        steps = _steps(repos, skip=frozenset({STEP_BUILD, STEP_SEARCH}))

        assert _to_run(steps) == [STEP_TAGS, STEP_WIKI, STEP_SYNC]
        assert len(steps) == 7  # all of them are still listed
        build = next(step for step in steps if step.name == STEP_BUILD)
        assert build.skipped_because == "left out with --skip"

    def test_a_page_no_title_owns_is_not_built_or_put_to_jev(self, repos: Repos) -> None:
        steps = get_follow_through_steps(1, "250", "", repos, is_renumbered=True, jev=True)

        assert _to_run(steps) == [STEP_TAGS, STEP_WIKI, STEP_SYNC]
        build = next(step for step in steps if step.name == STEP_BUILD)
        assert build.skipped_because == "no title owns this page"

    def test_a_repository_that_is_not_there_is_not_run_in(self, repos: Repos) -> None:
        repos.wiki.rmdir()

        steps = _steps(repos)

        assert STEP_WIKI not in _to_run(steps)
        wiki = next(step for step in steps if step.name == STEP_WIKI)
        assert str(repos.wiki) in wiki.skipped_because

    def test_every_step_that_can_be_skipped_is_a_step(self, repos: Repos) -> None:
        assert set(SKIPPABLE_STEPS) <= {step.name for step in _steps(repos)}

    def test_a_command_with_a_space_in_it_is_quoted_for_typing(self, repos: Repos) -> None:
        build = next(step for step in _steps(repos) if step.name == STEP_BUILD)

        assert build.command.endswith('--title "Vacation Time"')


class TestRunSteps:
    @staticmethod
    def _step(name: str, skipped_because: str = "") -> Step:
        return Step(name, f"do {name}", ("true",), Path(), skipped_because)

    def test_the_steps_are_run_in_order(self) -> None:
        ran: list[str] = []

        def runner(step: Step) -> int:
            ran.append(step.name)
            return 0

        code = run_steps([self._step("a"), self._step("b")], runner, dry_run=False)

        assert code == 0
        assert ran == ["a", "b"]

    def test_a_skipped_step_is_not_run(self) -> None:
        ran: list[str] = []

        def runner(step: Step) -> int:
            ran.append(step.name)
            return 0

        run_steps([self._step("a", "billed"), self._step("b")], runner, dry_run=False)

        assert ran == ["b"]

    def test_the_first_failure_stops_the_rest(self, capsys: pytest.CaptureFixture[str]) -> None:
        ran: list[str] = []

        def runner(step: Step) -> int:
            ran.append(step.name)
            return 3 if step.name == "b" else 0

        steps = [self._step("a"), self._step("b"), self._step("c"), self._step("d", "billed")]
        code = run_steps(steps, runner, dry_run=False)

        assert code == 3
        assert ran == ["a", "b"]
        out = capsys.readouterr().out
        assert "FAILED: b gave exit code 3" in out
        assert "c: do c" in out
        assert "d: do d" not in out.split("FAILED")[1]

    def test_a_dry_run_runs_nothing_and_prints_every_command(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def runner(_step: Step) -> int:
            pytest.fail("a dry run ran a command")

        code = run_steps([self._step("a"), self._step("b", "billed")], runner, dry_run=True)

        assert code == 0
        out = capsys.readouterr().out
        assert out.count("   true") == 2
        assert "dry run: not run." in out
        assert "NOT RUN: billed." in out

    def test_a_dry_run_runs_a_steps_reporting_form(self) -> None:
        ran: list[tuple[str, ...]] = []

        def runner(step: Step) -> int:
            ran.append(step.argv)
            return 0

        step = Step("tags", "move the tags", ("rebox", "--write"), Path(), "", ("rebox",))
        run_steps([step, self._step("b")], runner, dry_run=True)

        assert ran == [("rebox",)]

    def test_a_skipped_steps_reporting_form_is_not_run_either(self) -> None:
        def runner(_step: Step) -> int:
            pytest.fail("a skipped step ran")

        step = Step("tags", "move the tags", ("rebox", "--write"), Path(), "left out", ("rebox",))

        assert run_steps([step], runner, dry_run=True) == 0


class TestKeepBeforeCopy:
    BOXES_ONLY = {"size": [2000, 3000], "panels": [TOP, BOTTOM_L]}  # noqa: RUF012
    WITH_OUTLINES = {  # noqa: RUF012
        "size": [2000, 3000],
        "panels": [TOP],
        "outlines": [[[100, 100], [1799, 100], [1799, 699], [100, 699]]],
    }

    def test_segments_without_outlines_are_kept(self, tmp_path: Path) -> None:
        segments_file = tmp_path / "024.json"
        segments_file.write_text(json.dumps(self.BOXES_ONLY))
        before_file = get_before_file(tmp_path / "work", 21, "024")

        before = keep_before_copy(segments_file, before_file)

        assert before == self.BOXES_ONLY
        assert json.loads(before_file.read_text()) == self.BOXES_ONLY
        assert before_file.name == "21-024.before.json"

    def test_tracing_again_does_not_replace_the_true_before(self, tmp_path: Path) -> None:
        segments_file = tmp_path / "024.json"
        before_file = get_before_file(tmp_path / "work", 21, "024")
        segments_file.write_text(json.dumps(self.BOXES_ONLY))
        keep_before_copy(segments_file, before_file)
        # The page now has outlines, and is traced a second time to correct them.
        segments_file.write_text(json.dumps(self.WITH_OUTLINES))

        before = keep_before_copy(segments_file, before_file)

        assert before == self.BOXES_ONLY
        assert json.loads(before_file.read_text()) == self.BOXES_ONLY

    def test_a_page_that_already_had_outlines_has_no_known_before(self, tmp_path: Path) -> None:
        segments_file = tmp_path / "024.json"
        segments_file.write_text(json.dumps(self.WITH_OUTLINES))
        before_file = get_before_file(tmp_path / "work", 21, "024")

        assert keep_before_copy(segments_file, before_file) is None
        assert not before_file.exists()

    def test_a_page_with_no_segments_has_no_before(self, tmp_path: Path) -> None:
        before_file = get_before_file(tmp_path / "work", 21, "024")

        assert keep_before_copy(tmp_path / "024.json", before_file) is None


PAGE_SIZE = (400, 600)
# An L-shaped panel across the top and down the right, and a panel in its corner.
L_SHAPE = [(20, 20), (380, 20), (380, 280), (220, 280), (220, 140), (20, 140)]
IN_THE_CORNER = [(20, 160), (200, 160), (200, 280), (20, 280)]
# What a rectangle-only segmenter made of them: the L's box, which holds the corner panel.
L_BOX_ONLY = {"size": list(PAGE_SIZE), "panels": [[20, 20, 361, 261]]}


def _list_row(volume: int, page: str) -> dict[str, str]:
    return dict.fromkeys(LIST_COLUMNS, "") | {"volume": str(volume), "page": page}


class TestTheFirstStep:
    """Tracing a drawn page: what is written, and what is said about its panels."""

    @pytest.fixture
    def page(self, tmp_path: Path) -> OutlinedPage:
        image = Image.new("RGB", PAGE_SIZE, "white")
        draw = ImageDraw.Draw(image)
        for panel in (L_SHAPE, IN_THE_CORNER):
            draw.polygon(panel, fill=(170, 210, 230), outline="black", width=3)
        srce_file = tmp_path / "restored" / "062.png"
        srce_file.parent.mkdir()
        image.save(srce_file)

        override_files = PanelOverrideFiles(tmp_path / "fixes" / "bounded", "062")
        override_files.bounded_dir.mkdir(parents=True)
        segments_file = tmp_path / "segments" / "062.json"
        segments_file.parent.mkdir()
        segments_file.write_text(json.dumps(L_BOX_ONLY))
        tags_root = tmp_path / "tags"
        tags_root.mkdir()
        rows = [_list_row(22, "062"), _list_row(22, "070"), _list_row(23, "062")]
        for name in (RANKED_LIST_FILE, BY_VOLUME_LIST_FILE):
            with (tags_root / name).open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=LIST_COLUMNS, delimiter="\t")
                writer.writeheader()
                writer.writerows(rows)
        return OutlinedPage(
            22,
            "062",
            srce_file,
            override_files,
            segments_file,
            get_before_file(tmp_path / "work", 22, "062"),
            tags_root,
        )

    @pytest.fixture
    def bounds_command(self, monkeypatch: pytest.MonkeyPatch, page: OutlinedPage) -> list[Step]:
        """Stand in for the panel bounds command: make the segments from the outlines."""
        ran: list[Step] = []

        def make_segments(step: Step) -> int:
            ran.append(step)
            # Numbered as the panel bounds command numbers them: in the page's own order,
            # if it has one.
            order_file = page.panel_order_file
            boxes, outlines = order_panel_outlines(
                json.loads(page.outlines_file.read_text()),
                read_panel_order_override(order_file) if order_file.is_file() else None,
            )
            segments = {"size": list(PAGE_SIZE), "panels": boxes, "outlines": outlines}
            page.segments_file.write_text(json.dumps(segments))
            return 0

        monkeypatch.setattr(outline_module, "run_command", make_segments)
        return ran

    @staticmethod
    def _trace(page: OutlinedPage, *, panels: int = 2, dry_run: bool = False) -> int:
        work_dir = page.before_file.parent.parent
        return outline_module._trace(  # noqa: SLF001
            page, work_dir, panels=panels, image_file=None, force=False, dry_run=dry_run
        )

    def test_it_writes_the_outlines_and_makes_the_segments_again(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._trace(page) == 0

        assert len(json.loads(page.outlines_file.read_text())) == 2
        assert [step.name for step in bounds_command] == ["panels"]
        argv = bounds_command[0].argv
        assert argv[argv.index("--fanta-page") + 1] == "62"
        assert argv[-1] == "--force"
        out = capsys.readouterr().out
        assert "1 -> 2 panels: 1>1 new>2. New: 2." in out
        assert "just show-panel-bounds 22 062" in out
        assert "just outline-page 22 62 --follow-through" in out

    def test_it_takes_the_page_off_the_list(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._trace(page) == 0

        assert bounds_command
        assert page.tags_root is not None
        for name in (RANKED_LIST_FILE, BY_VOLUME_LIST_FILE):
            left = [(row["volume"], row["page"]) for row in read_list(page.tags_root / name)]
            assert left == [("22", "070"), ("23", "062")]
        assert "2 are left on it" in capsys.readouterr().out

    def test_a_dry_run_leaves_the_page_on_the_list(
        self, page: OutlinedPage, bounds_command: list[Step]
    ) -> None:
        assert self._trace(page, dry_run=True) == 0

        assert bounds_command == []
        assert page.tags_root is not None
        assert len(read_list(page.tags_root / RANKED_LIST_FILE)) == 3

    def test_a_trace_that_is_not_written_leaves_the_page_on_the_list(
        self, page: OutlinedPage, bounds_command: list[Step]
    ) -> None:
        assert self._trace(page, panels=3) == 1

        assert bounds_command == []
        assert page.tags_root is not None
        assert len(read_list(page.tags_root / RANKED_LIST_FILE)) == 3

    def test_a_page_not_on_the_list_or_with_no_list_is_written_all_the_same(
        self, page: OutlinedPage, bounds_command: list[Step]
    ) -> None:
        assert page.tags_root is not None
        (page.tags_root / RANKED_LIST_FILE).unlink()

        assert self._trace(page) == 0

        assert bounds_command
        assert take_off_outline_list(replace(page, tags_root=None)) is None

    def test_it_keeps_the_segments_as_they_were(
        self, page: OutlinedPage, bounds_command: list[Step]
    ) -> None:
        self._trace(page)

        assert bounds_command
        assert json.loads(page.before_file.read_text()) == L_BOX_ONLY

    def test_a_dry_run_says_what_would_change_and_writes_nothing(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._trace(page, dry_run=True) == 0

        assert not page.outlines_file.exists()
        assert not page.before_file.exists()
        assert json.loads(page.segments_file.read_text()) == L_BOX_ONLY
        assert bounds_command == []
        out = capsys.readouterr().out
        assert "Dry run: nothing was written." in out
        assert "1 -> 2 panels: 1>1 new>2. New: 2." in out

    def test_a_page_with_a_bounds_override_is_not_touched(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        page.bounds_file.write_bytes(b"a jpg")

        assert self._trace(page) == 1

        assert not page.outlines_file.exists()
        assert not page.before_file.exists()
        assert bounds_command == []
        assert "cannot have that and outlines" in capsys.readouterr().out

    def test_a_trace_with_the_wrong_number_of_panels_stops_there(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._trace(page, panels=3) == 1

        assert not page.outlines_file.exists()
        assert bounds_command == []
        assert json.loads(page.segments_file.read_text()) == L_BOX_ONLY
        assert "Found 2 outlines where 3 panels were expected" in capsys.readouterr().out

    def test_segments_that_come_back_without_outlines_are_a_failure(
        self,
        page: OutlinedPage,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(outline_module, "run_command", lambda _step: 0)

        assert self._trace(page) == 1

        assert "has no outlines after being made again" in capsys.readouterr().out

    def test_a_failed_bounds_command_is_a_failure(
        self, page: OutlinedPage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(outline_module, "run_command", lambda _step: 2)

        assert self._trace(page) == 2

    # The corner panel is read second, as the L's box starts at the same corner: an order
    # file numbers it first, as an inset read before the panel it sits in would be.
    IN_THE_CORNER_FIRST = "[2, 1]"

    def test_a_dry_run_numbers_the_panels_in_the_pages_own_order(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        page.panel_order_file.write_text(self.IN_THE_CORNER_FIRST)

        assert self._trace(page, dry_run=True) == 0

        assert bounds_command == []
        out = capsys.readouterr().out
        assert f'Numbered in the page\'s own order, from "{page.panel_order_file}": 2, 1.' in out
        assert "1 -> 2 panels: new>1 1>2. New: 1." in out

    def test_the_segments_are_made_in_the_pages_own_order_and_so_is_what_is_said(
        self, page: OutlinedPage, bounds_command: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        page.panel_order_file.write_text(self.IN_THE_CORNER_FIRST)

        assert self._trace(page) == 0

        assert bounds_command
        # The outlines stay in reading order, the L first: the order file renumbers them.
        l_shape, in_the_corner = json.loads(page.outlines_file.read_text())
        assert get_outline_box(in_the_corner)[1] > get_outline_box(l_shape)[1]
        assert json.loads(page.segments_file.read_text())["panels"] == [
            get_outline_box(in_the_corner),
            get_outline_box(l_shape),
        ]
        assert "1 -> 2 panels: new>1 1>2. New: 1." in capsys.readouterr().out

    @pytest.mark.parametrize(
        "order",
        [
            pytest.param("[1, 2, 3]", id="more panels than traced"),
            pytest.param("[1, 1]", id="a panel twice"),
            pytest.param('{"order": [2, 1]}', id="not a list"),
            pytest.param("[2, 1", id="not JSON"),
        ],
    )
    def test_an_order_that_does_not_fit_stops_before_anything_is_written(
        self,
        page: OutlinedPage,
        bounds_command: list[Step],
        capsys: pytest.CaptureFixture[str],
        order: str,
    ) -> None:
        page.panel_order_file.write_text(order)

        assert self._trace(page) == 1

        assert not page.outlines_file.exists()
        assert not page.before_file.exists()
        assert bounds_command == []
        assert json.loads(page.segments_file.read_text()) == L_BOX_ONLY
        assert page.tags_root is not None
        assert len(read_list(page.tags_root / RANKED_LIST_FILE)) == 3
        assert f'The page\'s panel order, "{page.panel_order_file}"' in capsys.readouterr().out


class TestTheSecondStep:
    """What the follow-through takes as a page whose panels changed."""

    BOXES = {"size": list(PAGE_SIZE), "panels": [[20, 20, 361, 121], [20, 160, 181, 121]]}  # noqa: RUF012
    WITH_OUTLINES = {  # noqa: RUF012
        **BOXES,
        "outlines": [L_SHAPE, IN_THE_CORNER],
    }

    @pytest.fixture
    def page(self, tmp_path: Path) -> OutlinedPage:
        override_files = PanelOverrideFiles(tmp_path / "fixes" / "bounded", "171")
        override_files.bounded_dir.mkdir(parents=True)
        segments_file = tmp_path / "segments" / "171.json"
        segments_file.parent.mkdir()
        return OutlinedPage(
            4,
            "171",
            tmp_path / "restored" / "171.png",
            override_files,
            segments_file,
            get_before_file(tmp_path / "work", 4, "171"),
        )

    @pytest.fixture
    def ran(self, monkeypatch: pytest.MonkeyPatch) -> list[Step]:
        """Stand in for the commands, and for the title that owns the page."""
        steps: list[Step] = []

        def run(step: Step) -> int:
            steps.append(step)
            return 0

        monkeypatch.setattr(outline_module, "run_command", run)
        monkeypatch.setattr(
            outline_module, "get_title_from_volume_page", lambda *_args: ("A Title", None)
        )
        return steps

    @staticmethod
    def _write(file: Path, content: bytes | str, mtime: float) -> None:
        if isinstance(content, bytes):
            file.write_bytes(content)
        else:
            file.write_text(content)
        os.utime(file, (mtime, mtime))

    @staticmethod
    def _follow_through(page: OutlinedPage) -> int:
        return outline_module._follow_through(  # noqa: SLF001
            # Only the title is looked up with it, and that is stood in for.
            cast("ComicsDatabase", None),
            page,
            jev=False,
            search_index=False,
            figures_checked=False,
            skip=frozenset(),
            dry_run=True,
        )

    def test_a_page_with_outlines_is_followed_from_its_outlines(self, page: OutlinedPage) -> None:
        page.segments_file.write_text(json.dumps(self.WITH_OUTLINES))
        page.bounds_file.write_bytes(b"a jpg")

        override = get_follow_through_override(page, self.WITH_OUTLINES)

        assert override == page.outlines_file

    def test_a_page_given_new_bounds_is_followed_from_them(self, page: OutlinedPage) -> None:
        page.bounds_file.write_bytes(b"a jpg")

        assert get_follow_through_override(page, self.BOXES) == page.bounds_file

    def test_a_page_with_neither_has_nothing_to_follow(self, page: OutlinedPage) -> None:
        assert get_follow_through_override(page, self.BOXES) is None
        page.bounds_file.write_bytes(b"a jpg")
        assert get_follow_through_override(page, None) is None

    def test_a_re_bounded_page_is_brought_into_step(
        self, page: OutlinedPage, ran: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._write(page.bounds_file, b"a jpg", 1_000)
        self._write(page.segments_file, json.dumps(self.BOXES), 2_000)

        assert self._follow_through(page) == 0

        # A dry run runs only the tags step's reporting form, which says how panels changed.
        assert [step.name for step in ran] == [STEP_TAGS]
        assert "--write" not in ran[0].argv
        out = capsys.readouterr().out
        assert "The page has new bounds." in out
        assert "not known whether panels were renumbered" in out

    def test_a_before_copy_from_an_old_trace_does_not_speak_for_new_bounds(
        self, page: OutlinedPage, ran: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Kept when the page was once traced: three panels, of which the new bounds keep
        # none where it was. Read as the page's "before", it would stop everything.
        page.before_file.parent.mkdir(parents=True)
        page.before_file.write_text(
            json.dumps({"size": list(PAGE_SIZE), "panels": [[300, 400, 90, 90]] * 3})
        )
        self._write(page.bounds_file, b"a jpg", 1_000)
        self._write(page.segments_file, json.dumps(self.BOXES), 2_000)

        assert self._follow_through(page) == 0

        assert ran
        assert "GONE" not in capsys.readouterr().out

    def test_new_bounds_newer_than_the_segments_stop_it(
        self, page: OutlinedPage, ran: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._write(page.segments_file, json.dumps(self.BOXES), 1_000)
        self._write(page.bounds_file, b"a jpg", 2_000)

        assert self._follow_through(page) == 1

        assert ran == []
        assert "is newer than" in capsys.readouterr().out

    def test_a_page_with_neither_outlines_nor_new_bounds_is_refused(
        self, page: OutlinedPage, ran: list[Step], capsys: pytest.CaptureFixture[str]
    ) -> None:
        page.segments_file.write_text(json.dumps(self.BOXES))

        assert self._follow_through(page) == 1

        assert ran == []
        assert "has no outlines, and the page has no bounds override" in capsys.readouterr().out

    @pytest.fixture
    def page_without_its_filler(self, page: OutlinedPage) -> OutlinedPage:
        """Return a page given outlines that leave out its last box."""
        assert page.before_file is not None
        page.before_file.parent.mkdir(parents=True)
        before = {**self.BOXES, "panels": [*self.BOXES["panels"], [260, 420, 121, 90]]}
        page.before_file.write_text(json.dumps(before))
        page.segments_file.write_text(json.dumps(self.WITH_OUTLINES))
        return page

    def _drop(self, page: OutlinedPage, *panels: int) -> int:
        return outline_module._follow_through(  # noqa: SLF001
            cast("ComicsDatabase", None),
            page,
            jev=False,
            search_index=False,
            figures_checked=False,
            skip=frozenset(),
            dry_run=True,
            drop_panels=frozenset(panels),
        )

    def test_a_lost_panel_stops_it_and_says_how_to_drop_one(
        self,
        page_without_its_filler: OutlinedPage,
        ran: list[Step],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert self._drop(page_without_its_filler) == 1

        assert ran == []
        assert "add --drop-panels 3." in capsys.readouterr().out

    def test_a_panel_named_to_be_dropped_does_not_stop_it(
        self, page_without_its_filler: OutlinedPage, ran: list[Step]
    ) -> None:
        assert self._drop(page_without_its_filler, 3) == 0

        assert [step.name for step in ran] == [STEP_TAGS]
        assert ran[0].argv[-2:] == ("--drop-panels", "3")

    def test_naming_a_panel_the_page_still_has_stops_it(
        self,
        page_without_its_filler: OutlinedPage,
        ran: list[Step],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert self._drop(page_without_its_filler, 2, 3) == 1

        assert ran == []
        assert "--drop-panels names old 2, which the page still has" in capsys.readouterr().out


class TestAPageOutlinedAgain:
    """A page outlined, followed through, and outlined again without its filler.

    The copy from before its first outlines has the filler as panel 2. Those outlines found
    another panel, so in the panel tags, which followed them, it is panel 3.
    """

    FILLER = [260, 420, 121, 90]  # noqa: RUF012
    ORIGINAL = [[20, 20, 361, 261], FILLER]  # noqa: RUF012
    FIRST_TIME = [[20, 20, 361, 121], [20, 160, 181, 121], FILLER]  # noqa: RUF012
    NOW = FIRST_TIME[:2]

    @pytest.fixture
    def page(self, tmp_path: Path) -> OutlinedPage:
        override_files = PanelOverrideFiles(tmp_path / "fixes", "171")
        segments = {
            "size": list(PAGE_SIZE),
            "panels": self.NOW,
            "outlines": [L_SHAPE, IN_THE_CORNER],
        }
        segments_file = tmp_path / "171.json"
        segments_file.write_text(json.dumps(segments))
        before_file = tmp_path / "before.json"
        before_file.write_text(json.dumps({"size": list(PAGE_SIZE), "panels": self.ORIGINAL}))
        return OutlinedPage(
            4, "171", tmp_path / "171.png", override_files, segments_file, before_file, tmp_path
        )

    @staticmethod
    def _follow(
        page: OutlinedPage, tagged: list[list[int]], drop: set[int], ran: list[Step]
    ) -> int:
        assert page.tags_root is not None
        _write_tags(
            page.tags_root / "Vol 4" / "171.json",
            [_tag_panel(box, silhouette=0.5, things=True) for box in tagged],
        )
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(outline_module, "run_command", lambda step: ran.append(step) or 0)
            patch.setattr(
                outline_module, "get_title_from_volume_page", lambda *_args: ("A Title", None)
            )
            return outline_module._follow_through(  # noqa: SLF001
                cast("ComicsDatabase", _VolumeTitles()),
                page,
                jev=False,
                search_index=False,
                figures_checked=False,
                skip=frozenset(),
                dry_run=True,
                drop_panels=frozenset(drop),
            )

    def test_a_panel_is_dropped_by_the_number_its_tags_have(self, page: OutlinedPage) -> None:
        ran: list[Step] = []

        assert self._follow(page, self.FIRST_TIME, {3}, ran) == 0

        assert ran[0].argv[-2:] == ("--drop-panels", "3")

    def test_the_number_it_had_before_that_is_refused(
        self, page: OutlinedPage, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ran: list[Step] = []

        assert self._follow(page, self.FIRST_TIME, {2}, ran) == 1

        assert ran == []
        assert "GONE: old 3." in capsys.readouterr().out

    @pytest.mark.parametrize("drop", [{3}, set()])
    def test_it_can_be_run_again_once_the_tags_have_moved(
        self, page: OutlinedPage, drop: set[int], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._follow(page, self.NOW, drop, []) == 0

        out = capsys.readouterr().out
        assert "The panel tags are on the new panels." in out
        assert "GONE" not in out


def _tag_panel(box: list[int], *, silhouette: float | None, things: bool) -> dict:
    return {
        "index": 0,
        "box": box,
        "tags": {
            "silhouette": {"label": None, "jev_score": silhouette},
            "things": {"jev": {"car": 0.1}} if things else {},
        },
    }


def _write_tags(tags_file: Path, panels: list[dict]) -> None:
    tags_file.parent.mkdir(parents=True, exist_ok=True)
    tags_file.write_text(json.dumps({"page": {}, "panels": panels}))


class _VolumeTitles:
    """Stands in for the comics database: only volume titles are asked of it."""

    @staticmethod
    def get_fantagraphics_volume_title(volume: int) -> str:
        return f"Vol {volume}"


class TestTheSecondStepRun:
    """What a follow-through that runs says is still to do."""

    # Two side by side, then one across: the tags still hold the old split top row.
    OLD = [[20, 20, 170, 121], [210, 20, 171, 121], [20, 160, 181, 121]]  # noqa: RUF012
    NEW = [[20, 20, 361, 121], [20, 160, 181, 121]]  # noqa: RUF012

    @pytest.fixture
    def page(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> OutlinedPage:
        override_files = PanelOverrideFiles(tmp_path / "fixes" / "bounded", "171")
        override_files.bounded_dir.mkdir(parents=True)
        segments_file = tmp_path / "segments" / "171.json"
        segments_file.parent.mkdir()
        tags_root = tmp_path / "tags"
        tags_root.mkdir()
        with (tags_root / RANKED_LIST_FILE).open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=LIST_COLUMNS, delimiter="\t")
            writer.writeheader()
            writer.writerows([_list_row(4, "171")])
        _write_tags(
            tags_root / "Vol 4" / "171.json",
            [_tag_panel(box, silhouette=0.5, things=True) for box in self.OLD],
        )
        override_files.bounds_file.write_bytes(b"a jpg")
        os.utime(override_files.bounds_file, (1_000, 1_000))
        segments_file.write_text(json.dumps({"size": list(PAGE_SIZE), "panels": self.NEW}))
        os.utime(segments_file, (2_000, 2_000))

        def move_tags(step: Step) -> int:
            # The tags step: the boxes move, and the panel made whole loses its scores.
            if step.name == STEP_TAGS:
                _write_tags(
                    tags_root / "Vol 4" / "171.json",
                    [
                        _tag_panel(self.NEW[0], silhouette=None, things=False),
                        _tag_panel(self.NEW[1], silhouette=0.5, things=True),
                    ],
                )
            return 0

        monkeypatch.setattr(outline_module, "run_command", move_tags)
        monkeypatch.setattr(
            outline_module, "get_title_from_volume_page", lambda *_args: ("A Title", None)
        )
        monkeypatch.setattr(outline_module, "_print_uncommitted", lambda *_args: None)
        return OutlinedPage(
            4,
            "171",
            tmp_path / "restored" / "171.png",
            override_files,
            segments_file,
            get_before_file(tmp_path / "work", 4, "171"),
            tags_root,
        )

    @staticmethod
    def _follow_through(page: OutlinedPage, *, dry_run: bool) -> int:
        return outline_module._follow_through(  # noqa: SLF001
            cast("ComicsDatabase", _VolumeTitles()),
            page,
            jev=False,
            search_index=False,
            figures_checked=False,
            skip=frozenset(),
            dry_run=dry_run,
        )

    def test_it_says_what_is_still_to_do_for_a_re_bounded_page(
        self, page: OutlinedPage, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._follow_through(page, dry_run=False) == 0

        out = capsys.readouterr().out
        assert "Against its panel tags' boxes: 3 -> 2 panels" in out
        assert "Still to do for this page:" in out
        assert 'just outline-no 4 171 --note "re-bounded: <why>"' in out
        assert "1 of its panels have no Jev scores" in out
        assert "Its panels were renumbered" in out

    def test_a_dry_run_says_how_the_panels_changed_but_not_what_is_owed(
        self, page: OutlinedPage, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._follow_through(page, dry_run=True) == 0

        out = capsys.readouterr().out
        assert "Against its panel tags' boxes: 3 -> 2 panels" in out
        assert "renumbered and search shows their old numbers" in out
        assert "Still to do" not in out


class TestStillToDo:
    @pytest.fixture
    def page(self, tmp_path: Path) -> OutlinedPage:
        return OutlinedPage(
            6,
            "124",
            tmp_path / "124.png",
            PanelOverrideFiles(tmp_path, "124"),
            tmp_path / "124.json",
            tmp_path / "before.json",
        )

    TAGGED = TaggedPage(6, "124", "Donald of the Coast Guard")
    NOTHING = StillOwed(
        re_bounded=True, on_list=False, without_scores=0, is_renumbered=False, search_index=False
    )

    def test_nothing_is_owed(self, page: OutlinedPage, repos: Repos) -> None:
        assert get_still_to_do(page, self.TAGGED, repos, self.NOTHING) == []

    def test_a_re_bounded_page_on_the_list_is_to_be_marked_no(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        (todo,) = get_still_to_do(page, self.TAGGED, repos, replace(self.NOTHING, on_list=True))

        assert 'just outline-no 6 124 --note "re-bounded: <why>"' in todo

    def test_an_outlined_page_is_not_marked_no(self, page: OutlinedPage, repos: Repos) -> None:
        owed = replace(self.NOTHING, re_bounded=False, on_list=True)

        assert get_still_to_do(page, self.TAGGED, repos, owed) == []

    def test_panels_without_scores_are_put_to_jev_without_force(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        # A one-pager is asked about as its collection page.
        tagged = TaggedPage(1, "504", "All One-Pagers")

        (todo,) = get_still_to_do(page, tagged, repos, replace(self.NOTHING, without_scores=2))

        assert todo.startswith("2 of its panels have no Jev scores")
        assert 'barks-ocr-panel-tags jev --title "All One-Pagers" --page 504' in todo
        assert 'barks-ocr-panel-things jev --title "All One-Pagers" --page 504' in todo
        assert "--force" not in todo.splitlines()[1]

    def test_held_back_jev_says_which_pages_to_follow_through_and_then_asks_with_force(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        owed = replace(self.NOTHING, without_scores=2, jev_held_for=("120", "126"))

        (todo,) = get_still_to_do(page, self.TAGGED, repos, owed)

        lines = todo.splitlines()
        assert lines[0].startswith("Jev was held back: the panel tags of page 120, 126")
        assert lines[1:3] == [
            "  just outline-page 6 120 --follow-through",
            "  just outline-page 6 126 --follow-through",
        ]
        assert lines[3].endswith(
            'barks-ocr-panel-tags jev --title "Donald of the Coast Guard" --page 124 --force'
        )
        assert lines[4].endswith(
            'barks-ocr-panel-things jev --title "Donald of the Coast Guard" --page 124 --force'
        )
        # Asking with --force covers the panels with no scores: they are not said twice.
        assert "have no Jev scores" not in todo

    def test_a_page_no_title_owns_is_not_put_to_jev(self, page: OutlinedPage, repos: Repos) -> None:
        tagged = TaggedPage(6, "124", "")

        assert get_still_to_do(page, tagged, repos, replace(self.NOTHING, without_scores=2)) == []

    def test_the_list_of_things_is_owed_after_a_drop_that_leaves_jev_nothing_to_ask(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        owed = replace(self.NOTHING, dropped=(8,))

        (todo,) = get_still_to_do(page, self.TAGGED, repos, owed)

        assert "Old panel 8 may still be in the list" in todo
        assert "barks-ocr-panel-things list" in todo
        # Asking Jev writes the list too.
        (todo,) = get_still_to_do(page, self.TAGGED, repos, replace(owed, without_scores=1))
        assert "barks-ocr-panel-things list" not in todo

    def test_the_search_index_is_owed_after_a_renumbering(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        (todo,) = get_still_to_do(
            page, self.TAGGED, repos, replace(self.NOTHING, is_renumbered=True)
        )

        assert todo.startswith("Its panels were renumbered")
        assert todo.endswith(f"cd {repos.ocr} && just create-index --tag")

    def test_the_search_index_may_be_owed_when_that_is_not_known(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        (todo,) = get_still_to_do(
            page, self.TAGGED, repos, replace(self.NOTHING, is_renumbered=None)
        )

        assert todo.startswith("If its panels were renumbered")

    def test_the_search_index_is_not_owed_once_it_is_rebuilt(
        self, page: OutlinedPage, repos: Repos
    ) -> None:
        owed = replace(self.NOTHING, is_renumbered=True, search_index=True)

        assert get_still_to_do(page, self.TAGGED, repos, owed) == []


class TestFromThePanelTags:
    def test_changes_are_known_from_old_boxes(self, tmp_path: Path) -> None:
        tags_file = tmp_path / "124.json"
        _write_tags(
            tags_file,
            [_tag_panel(box, silhouette=0.5, things=True) for box in TestTheSecondStepRun.OLD],
        )

        changes = get_tags_changes(tags_file, TestTheSecondStepRun.NEW)

        assert changes is not None
        assert changes.is_renumbered
        # One half of the old top row carries on as the whole; the other is a piece of it.
        assert len(changes.merged) == 1
        assert changes.new_count == 2

    def test_tags_already_on_the_new_boxes_say_nothing(self, tmp_path: Path) -> None:
        tags_file = tmp_path / "124.json"
        _write_tags(
            tags_file,
            [_tag_panel(box, silhouette=0.5, things=True) for box in TestTheSecondStepRun.NEW],
        )

        assert get_tags_changes(tags_file, TestTheSecondStepRun.NEW) is None
        assert get_tags_changes(None, TestTheSecondStepRun.NEW) is None
        assert get_tags_changes(tmp_path / "missing.json", TestTheSecondStepRun.NEW) is None

    def test_a_panel_missing_either_answer_has_no_scores(self, tmp_path: Path) -> None:
        tags_file = tmp_path / "124.json"
        _write_tags(
            tags_file,
            [
                _tag_panel([0, 0, 9, 9], silhouette=0.5, things=True),
                _tag_panel([0, 0, 9, 9], silhouette=None, things=True),
                _tag_panel([0, 0, 9, 9], silhouette=0.5, things=False),
            ],
        )

        assert count_panels_without_scores(tags_file) == 2
        assert count_panels_without_scores(None) == 0

    def test_only_its_own_page_is_on_the_list(self, tmp_path: Path) -> None:
        page = OutlinedPage(
            6, "124", tmp_path, PanelOverrideFiles(tmp_path, "124"), tmp_path, tmp_path, tmp_path
        )
        with (tmp_path / RANKED_LIST_FILE).open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=LIST_COLUMNS, delimiter="\t")
            writer.writeheader()
            writer.writerows([_list_row(6, "125")])

        assert not is_on_outline_list(page)
        assert not is_on_outline_list(replace(page, tags_root=None))
        assert is_on_outline_list(replace(page, page_str="125"))


class TestGetTaggedPage:
    def test_a_story_page_is_tagged_and_built_as_itself(self) -> None:
        assert get_tagged_page(4, "171", "The Peaceful Hills") == TaggedPage(
            4, "171", "The Peaceful Hills"
        )

    def test_a_page_no_title_owns_is_left_as_it_is(self) -> None:
        assert get_tagged_page(1, "250", "") == TaggedPage(1, "250", "")

    def test_a_one_pager_is_tagged_and_built_in_the_collection(self) -> None:
        one_pager = get_located_one_pagers()[0]
        slot = get_one_pager_collection_slot(one_pager)
        volume, page = get_one_pager_fanta_vol_and_page(one_pager)
        assert slot is not None
        assert volume is not None
        assert page is not None

        tagged = get_tagged_page(volume, f"{page:03d}", ENUM_TO_STR_TITLE[one_pager])

        assert tagged == TaggedPage(ONE_PAGER_COLLECTION_VOLUME, f"{slot:03d}", "All One-Pagers")

    def test_the_steps_for_a_one_pager_name_its_collection_page(self, repos: Repos) -> None:
        tagged = TaggedPage(ONE_PAGER_COLLECTION_VOLUME, "504", "All One-Pagers")

        steps = get_follow_through_steps(
            tagged.volume, tagged.page_str, tagged.title, repos, is_renumbered=False, jev=True
        )

        by_name = {step.name: step.argv for step in steps if step.name != STEP_JEV}
        tags = by_name[STEP_TAGS]
        assert tags[tags.index("--volume") + 1] == "1"
        assert tags[tags.index("--page") + 1] == "504"
        assert by_name[STEP_BUILD][-1] == "All One-Pagers"
        for jev in (step.argv for step in steps if step.name == STEP_JEV):
            assert jev[jev.index("--title") + 1] == "All One-Pagers"
            assert jev[jev.index("--page") + 1] == "504"


class TestFindOutOfStepPages:
    """Which other pages of a title would stop Jev when it rebuilds the title's sheet."""

    BOXES = [[20, 20, 361, 121], [20, 160, 181, 121]]  # noqa: RUF012

    def _page(
        self, tmp_path: Path, page_str: str, tag_boxes: list[list[int]] | None
    ) -> tuple[Path, Path]:
        segments_file = tmp_path / "segments" / f"{page_str}.json"
        segments_file.parent.mkdir(exist_ok=True)
        segments_file.write_text(json.dumps({"size": list(PAGE_SIZE), "panels": self.BOXES}))
        tags_file = tmp_path / "tags" / f"{page_str}.json"
        tags_file.parent.mkdir(exist_ok=True)
        if tag_boxes is not None:
            panels = [{"index": i, "box": box, "tags": {}} for i, box in enumerate(tag_boxes, 1)]
            tags_file.write_text(json.dumps({"panels": panels}))
        return segments_file, tags_file

    def test_pages_whose_tags_are_on_other_boxes_are_out_of_step(self, tmp_path: Path) -> None:
        moved = [self.BOXES[0], [20, 160, 200, 121]]
        title_files = [
            self._page(tmp_path, "120", self.BOXES),
            self._page(tmp_path, "121", moved),
            self._page(tmp_path, "122", None),
            self._page(tmp_path, "123", [self.BOXES[0]]),
        ]

        assert find_out_of_step_pages(title_files, tmp_path / "elsewhere.json") == ["121", "123"]

    def test_the_page_being_followed_through_is_left_out(self, tmp_path: Path) -> None:
        own = self._page(tmp_path, "124", [self.BOXES[0]])

        assert find_out_of_step_pages([own], own[0]) == []

    def test_a_page_with_tags_and_no_segments_is_out_of_step(self, tmp_path: Path) -> None:
        segments_file, tags_file = self._page(tmp_path, "125", self.BOXES)
        segments_file.unlink()

        assert find_out_of_step_pages([(segments_file, tags_file)], tmp_path / "x.json") == ["125"]
