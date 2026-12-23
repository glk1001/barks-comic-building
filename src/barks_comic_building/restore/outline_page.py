# ruff: noqa: T201
"""Give a page panel outlines, and bring what used its old panels into step.

A page whose panels a rectangle cannot hold - a slanted gutter, an L-shaped panel with
another in its corner - is given outlines (see `trace_panel_outlines`). That changes
every one of the page's boxes and can change how many panels it has, and half a dozen
things outside the segments file go on holding what the old segments said. They were
brought into step by hand, one command at a time across four repositories, and a step
was easy to forget. This is those commands in their order.

It is two steps, because an outline is a trace and has to be looked at before anything
is built on it.

**The first step** traces the page, writes its outlines override, makes its segments
again and says how the panels changed: which only moved, which were renumbered, which
are new. Nothing but the page's own override and segments is touched, and its row of the
list of pages that may want outlines, which it leaves (see `outline_survey`). Look at the result
with `barks-show-panel-bounds`.

A page whose panels are not read in the order their places give - an inset read before
the panel it sits in - is numbered by hand, by an `NNN-panel-order.json` beside its
outlines, and its segments are made in that order. The first step says how the panels
changed in it too, its dry run included, and writes nothing if it does not fit the trace.

**The second step**, `--follow-through`, is run once the outlines are right:

1. the panel tags are moved onto the new boxes, and where panels were renumbered the
   page's OCR groups and page capture are renumbered with them (`barks-ocr`);
2. the wiki's index of pages is rebuilt, which stops if a figure names a renumbered panel
   and says what each should say. Correct them and run again with `--figures-checked`;
3. the panel segments are synced to the reader;
4. the page's title is built again, as the built comic is now older than its segments;
5. with `--search-index`, the entities are tagged again and the search index rebuilt.
   It is owed when panels were renumbered, takes minutes, and one rebuild serves any
   number of pages, so it is not done unless asked for;
6. with `--jev`, the page's panels are put to Jev again, as its scores were measured on
   crops by box. That is billed, so it is not done unless asked for. Jev rebuilds the
   contact sheet of the page's whole title, and stops at another page of it whose panel
   tags are out of step - one given new panels and not yet followed through - so while
   there is one, Jev is held back and the end says what to run.

Each is a command that could be typed by hand and is printed before it is run. The two
that can find something wrong come first and take seconds; the build and the search index
take minutes. The first that fails stops the rest. Every one is safe to run again, so the
answer to a failure is to put it right and run `--follow-through` again. Nothing is
committed anywhere. What is printed last is what is still owed for the page and is not
done here - taking a re-bounded page off the list, Jev for panels that have no scores, the
search index after a renumbering - with the command for each, and then what was changed
in the repositories that are under git.

**A panel that is gone** from the new outlines stops the second step before anything is
run, as its tags, lettering and notes have nowhere to go: the outlines are usually wrong.
One that was never a panel of the story - a drawing Fantagraphics put in the empty space
below a short gag, which the boxes took for a panel - is named with `--drop-panels 8`, by
the number it had, and its row is left out of the panel tags. The tags step will not drop
one that is still on the page, or that has lettering or a label. The build crops a page to
where its panels reach, so a page whose filler was its whole bottom row is built shorter
without it, unless an `NNN-overall-bounds-only.jpg` beside its outlines keeps the room.

**A page given new bounds by hand** - an `NNN.jpg` bounds override, its segments made again
from it - leaves the same things behind as one given outlines, and `--follow-through` brings
them into step the same way. There is no first step for it, and so no copy of the segments
as they were: how the panels changed is worked out from the panel tags' boxes, which are
the old ones until the tags step moves them, and that step stops if a panel is nowhere on
the page.

**A one-pager** is given outlines on its own page, but is tagged and built as a page of
the "All One-Pagers" collection: its panel tags are under its collection page, and it is
in no comic but the collection's. So the follow-through's tags, build and Jev steps are
run for the collection page; the tags step renumbers the OCR, which is kept under the
one-pager's own page, there.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import typer
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE, STR_TITLE_TO_ENUM, Titles
from barks_fantagraphics.comic_book import get_page_str
from barks_fantagraphics.comic_book_info import (
    ONE_PAGER_COLLECTION_VOLUME,
    ONE_PAGERS,
    get_one_pager_collection_slot,
)
from barks_fantagraphics.comics_consts import PageType
from barks_fantagraphics.comics_database import ComicsDatabase
from barks_fantagraphics.comics_helpers import get_title_from_volume_page
from comic_utils.common_typer_options import LogLevelArg
from comic_utils.panel_override_files import PanelOverrideFiles
from comic_utils.panel_segmentation import (
    RawPanel,
    apply_panel_order_override,
    find_absorbing_panels,
    get_outline_box,
    get_panel_outlines,
    match_panels,
    read_panel_order_override,
)
from loguru import logger

from barks_comic_building.cli_setup import get_comic_titles, init_logging
from barks_comic_building.restore.batch_panel_bounds import one_pagers_on_pages
from barks_comic_building.restore.outline_survey import (
    BY_VOLUME_LIST_FILE,
    RANKED_LIST_FILE,
    get_tags_root,
    read_list,
    take_off_lists,
)
from barks_comic_building.restore.trace_panel_outlines import (
    OutlinesNotWrittenError,
    find_page,
    write_page_outlines,
)

APP_LOGGING_NAME = "pout"

PANEL_BOUNDS_WORK_SUBDIR = "panel-bounds"
BEFORE_SUBDIR = "outline-page"

OCR_REPO = "barks-ocr"
READER_REPO = "barks-compleat-reader"
WIKI_REPO = "barks-wiki"

PANEL_TAGS_DIRNAME = "Fantagraphics-restored-panel-tags"

STEP_TAGS = "tags"
STEP_BUILD = "build"
STEP_SYNC = "sync"
STEP_WIKI = "wiki"
STEP_SEARCH = "search"
STEP_JEV = "jev"
SKIPPABLE_STEPS = (STEP_TAGS, STEP_BUILD, STEP_SYNC, STEP_WIKI, STEP_SEARCH)


@dataclass(frozen=True, slots=True)
class PanelChanges:
    """How a page's panels changed when it was segmented again.

    Attributes:
        moves: One move per panel, old>new, such as ``1>1 new>2 2>3``. An old panel that
            is now a piece of a new one moves to ``part of N``, and one that is nowhere
            on the page moves to ``nothing``.
        old_count: How many panels the page had.
        new_count: How many it has.
        gained: The numbers of the panels the page did not have before.
        merged: The old panels that are now pieces of a whole panel.
        lost: The old panels that are nowhere on the page now.
        has_new_numbers: Whether any panel that is still there has a new number.

    """

    moves: str
    old_count: int
    new_count: int
    gained: tuple[int, ...]
    merged: tuple[int, ...]
    lost: tuple[int, ...]
    has_new_numbers: bool

    @property
    def is_renumbered(self) -> bool:
        """Return whether anything that names a panel by number may now name another."""
        return bool(self.has_new_numbers or self.gained or self.merged or self.lost)

    def describe(self, drop: Collection[int] = ()) -> str:
        """Return the changes in a sentence or two, for a person.

        Args:
            drop: The old numbers of the panels whose tags are meant to go.

        """
        if not self.is_renumbered:
            return f"All {self.new_count} panels kept their numbers; only their boxes moved."

        parts = [f"{self.old_count} -> {self.new_count} panels: {self.moves}."]
        if self.gained:
            parts.append(f"New: {_numbers(self.gained)}.")
        if self.merged:
            parts.append(f"Now pieces of a whole panel: old {_numbers(self.merged)}.")
        if dropped := [number for number in self.lost if number in drop]:
            parts.append(f"Dropped: old {_numbers(dropped)}.")
        if lost := [number for number in self.lost if number not in drop]:
            parts.append(
                f"GONE: old {_numbers(lost)}. The panel tags will not be moved while a"
                f" panel is lost: check the outlines."
            )
        return " ".join(parts)


def _numbers(numbers: Sequence[int]) -> str:
    return ", ".join(str(number) for number in numbers)


def get_panel_changes(
    old_panels: Sequence[RawPanel], new_panels: Sequence[RawPanel]
) -> PanelChanges:
    """Work out how a page's panels changed, by pairing its old boxes with its new ones.

    Paired as `barks-ocr` pairs them to move its panel tags, so what is said here is
    what will be done there.

    Args:
        old_panels: The page's boxes as they were, each ``[x, y, w, h]``.
        new_panels: The page's boxes as they are.

    Returns:
        The changes.

    """
    match = match_panels(old_panels, new_panels)
    merged_into = find_absorbing_panels(old_panels, new_panels, match)

    moves = [
        f"new>{new}" if old_at is None else f"{old_at + 1}>{new}"
        for new, old_at in enumerate(match.old_for_new, start=1)
    ]
    moves += [
        f"{old_at + 1}>"
        + (f"part of {merged_into[old_at] + 1}" if old_at in merged_into else "nothing")
        for old_at in match.unmatched_old
    ]
    return PanelChanges(
        moves=" ".join(moves),
        old_count=len(old_panels),
        new_count=len(new_panels),
        gained=tuple(new for new, old_at in enumerate(match.old_for_new, 1) if old_at is None),
        merged=tuple(old_at + 1 for old_at in match.unmatched_old if old_at in merged_into),
        lost=tuple(old_at + 1 for old_at in match.unmatched_old if old_at not in merged_into),
        has_new_numbers=any(
            old_at is not None and old_at != new_at
            for new_at, old_at in enumerate(match.old_for_new)
        ),
    )


@dataclass(frozen=True, slots=True)
class Repos:
    """Where this repository and the three beside it are."""

    own: Path
    ocr: Path
    reader: Path
    wiki: Path

    @classmethod
    def beside(cls, own: Path) -> "Repos":
        """Return the repositories as siblings of this one, which is how they are kept."""
        parent = own.parent
        return cls(own, parent / OCR_REPO, parent / READER_REPO, parent / WIKI_REPO)


@dataclass(frozen=True, slots=True)
class Step:
    """One command of the follow-through.

    Attributes:
        name: The step's short name, as `--skip` takes it.
        what: What the step is for, in a line.
        argv: The command.
        cwd: The directory to run it in.
        skipped_because: Why the step is not to be run, or empty if it is.
        preview_argv: A command that only reports what `argv` would do, for a dry run to
            run in its place; empty if the step has none.

    """

    name: str
    what: str
    argv: tuple[str, ...]
    cwd: Path
    skipped_because: str = ""
    preview_argv: tuple[str, ...] = ()

    @property
    def command(self) -> str:
        """Return the command as it could be typed, from the step's directory."""
        return " ".join(f'"{arg}"' if " " in arg else arg for arg in self.argv)


def _uv_run(project: Path, *args: str) -> tuple[str, ...]:
    return ("uv", "run", "--project", str(project), *args)


@dataclass(frozen=True, slots=True)
class TaggedPage:
    """Where a page's panel tags are, and the comic it is built in.

    Attributes:
        volume: The volume its panel tags are kept under.
        page_str: Its page number there, zero-padded.
        title: The title it is built in, or empty if none is.

    """

    volume: int
    page_str: str
    title: str


def get_tagged_page(volume: int, page_str: str, title: str) -> TaggedPage:
    """Return where a page's panel tags are and the comic it is built in.

    That is the page itself and its title, but for a one-pager: it is tagged under its page
    in the "All One-Pagers" collection, and built only as part of that collection.

    Args:
        volume: The Fantagraphics volume.
        page_str: The page's number in the volume, zero-padded.
        title: The title that owns the page, or empty if none does.

    Returns:
        Where its tags are and what it is built in.

    """
    title_enum = STR_TITLE_TO_ENUM.get(title)
    if title_enum is not None and title_enum in ONE_PAGERS:
        slot = get_one_pager_collection_slot(title_enum)
        if slot is not None:
            return TaggedPage(
                ONE_PAGER_COLLECTION_VOLUME,
                get_page_str(slot),
                ENUM_TO_STR_TITLE[Titles.ALL_ONE_PAGERS],
            )
    return TaggedPage(volume, page_str, title)


def get_follow_through_steps(  # noqa: PLR0913 -- one page's inputs, all distinct.
    volume: int,
    page_str: str,
    title: str,
    repos: Repos,
    *,
    is_renumbered: bool | None,
    jev: bool = False,
    search_index: bool = False,
    figures_checked: bool = False,
    skip: frozenset[str] = frozenset(),
    jev_held_for: Sequence[str] = (),
    drop_panels: Collection[int] = (),
) -> list[Step]:
    """List the commands that bring everything into step with a page's new panels.

    Args:
        volume: The volume the page's panel tags are kept under (see `get_tagged_page`).
        page_str: The page's number there, zero-padded.
        title: The title the page is built in, or empty if none is.
        repos: Where the repositories are.
        is_renumbered: Whether the page's panels were renumbered, or None if that is not
            known because the page was not given its outlines by this command.
        jev: Whether to put the page's panels to Jev again. It is billed.
        search_index: Whether to tag the entities again and rebuild the search index.
            It takes minutes and one rebuild serves any number of pages, so it is not
            done unless asked for.
        figures_checked: The wiki's figures that named a renumbered panel have been
            corrected, so its index is to be rebuilt without stopping for them.
        skip: The names of steps to leave out.
        jev_held_for: Other pages of the title whose panel tags are out of step with their
            segments (see `find_out_of_step_pages`). Jev stops at them, so it is held back.
        drop_panels: The old numbers of panels that are gone and whose tags are to go.

    Returns:
        The steps in the order to run them: the quick ones that can stop the rest come
        before the slow ones. A step that is not to be run is still listed, with why.

    """
    page = str(int(page_str))
    no_title = "" if title else "no title owns this page"
    not_asked = "it is billed: add --jev to run it"
    held = (
        f"held back: the panel tags of page {', '.join(jev_held_for)} of the title are out"
        f" of step with its segments, and Jev stops at them when it rebuilds the title's"
        f" contact sheet. Follow them through first: what to run is said at the end"
        if jev_held_for
        else ""
    )
    jev_skipped_because = no_title or (held if jev else not_asked)

    if search_index:
        no_search = ""
    elif is_renumbered:
        no_search = (
            "it takes minutes, so it waits to be asked for. The page's panels were"
            " renumbered and search shows their old numbers until it is done: add"
            ' --search-index, or run "just create-index --tag" in barks-ocr once, after'
            " the last page"
        )
    elif is_renumbered is None:
        no_search = (
            "not known whether panels were renumbered, as this command did not make the"
            " page's panels: add --search-index to run it"
        )
    else:
        no_search = "no panel was renumbered"

    rebox = _uv_run(
        repos.ocr,
        "barks-ocr-panel-tags",
        "rebox",
        "--volume",
        str(volume),
        "--page",
        page,
        *(("--drop-panels", ",".join(map(str, sorted(drop_panels)))) if drop_panels else ()),
    )
    steps = [
        Step(
            STEP_TAGS,
            "move the panel tags onto the new boxes, and renumber the page's OCR groups"
            " and page capture if its panels were renumbered",
            (*rebox, "--write", "--renumber"),
            repos.ocr,
            # Without --write it reports what it would move and renumber, and writes nothing.
            preview_argv=rebox,
        ),
        Step(
            STEP_WIKI,
            "rebuild the wiki's index of pages (it stops if a figure names a renumbered panel)",
            _uv_run(
                repos.reader,
                "python",
                "scripts/history_index.py",
                *(("--renumbered-ok",) if figures_checked else ()),
            ),
            repos.wiki,
        ),
        Step(
            STEP_SYNC,
            "sync the panel segments to the reader",
            _uv_run(
                repos.reader,
                "python",
                "scripts/fantagraphics-rsync-panel-segments-to-reader.py",
            ),
            repos.reader,
        ),
        Step(
            STEP_BUILD,
            "build the title again: the built comic is older than its new segments",
            _uv_run(repos.own, "barks-build", "--log-level", "INFO", "--title", title),
            repos.own,
            no_title,
        ),
        Step(
            STEP_SEARCH,
            "tag the entities again and rebuild the search index: both go by group, and the"
            " page's groups were put back in reading order",
            # Without --tag the build refuses: the entity sidecars name groups by id, and
            # renumbered panels move the ids of the groups after them.
            ("just", "create-index", "--tag"),
            repos.ocr,
            no_search,
        ),
        Step(
            STEP_JEV,
            "ask Jev the silhouette question again about this page's panels",
            _uv_run(
                repos.ocr,
                "barks-ocr-panel-tags",
                "jev",
                "--title",
                title,
                "--page",
                page,
                "--force",
            ),
            repos.ocr,
            jev_skipped_because,
        ),
        Step(
            STEP_JEV,
            "ask Jev again which things this page's panels show",
            _uv_run(
                repos.ocr,
                "barks-ocr-panel-things",
                "jev",
                "--title",
                title,
                "--page",
                page,
                "--force",
            ),
            repos.ocr,
            jev_skipped_because,
        ),
    ]

    return [
        _skipped(step, "left out with --skip")
        if step.name in skip
        else _skipped(step, f'there is no "{step.cwd}"')
        if not step.skipped_because and not step.cwd.is_dir()
        else step
        for step in steps
    ]


def _skipped(step: Step, because: str) -> Step:
    return replace(step, skipped_because=because)


Runner = Callable[[Step], int]


def run_command(step: Step) -> int:
    """Run a step's command in its directory and return its exit code.

    The command is another project's, run with `uv run --project`. This project's own
    virtual environment is taken out of its way, or uv warns that the two disagree.
    """
    # What has been printed so far goes out first, or a pipe shows it after the command's.
    sys.stdout.flush()
    env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    return subprocess.run(step.argv, cwd=step.cwd, env=env, check=False).returncode  # noqa: S603


def run_steps(steps: Sequence[Step], runner: Runner, *, dry_run: bool) -> int:
    """Run the steps in order, stopping at the first that fails.

    Args:
        steps: The steps.
        runner: What runs a step's command and returns its exit code.
        dry_run: Print each command and run none, but for a step's reporting form.

    Returns:
        0 if every step that was to run succeeded, else the failing step's exit code.

    """
    for at, step in enumerate(steps):
        print(f"\n== {step.name}: {step.what}")
        print(f"   in {step.cwd}")
        print(f"   {step.command}")
        if step.skipped_because:
            print(f"   NOT RUN: {step.skipped_because}.")
            continue
        if dry_run:
            if step.preview_argv:
                # The step has a form that only reports: what it says is worth having.
                print("   dry run: not run. What it would do:")
                runner(replace(step, argv=step.preview_argv))
            else:
                print("   dry run: not run.")
            continue

        code = runner(step)
        if code != 0:
            print(f"\nFAILED: {step.name} gave exit code {code}. Not run after it:")
            for later in steps[at + 1 :]:
                if not later.skipped_because:
                    print(f"   {later.name}: {later.what}")
            print("Put it right and run --follow-through again: every step is safe to repeat.")
            return code

    return 0


def get_before_file(work_dir: Path, volume: int, page_str: str) -> Path:
    """Return where a page's segments are kept as they were before it had outlines."""
    return work_dir / BEFORE_SUBDIR / f"{volume:02d}-{page_str}.before.json"


def _read_segments(segments_file: Path) -> dict[str, Any] | None:
    return json.loads(segments_file.read_text()) if segments_file.is_file() else None


def _has_outlines(segments: dict[str, Any] | None) -> bool:
    return segments is not None and any(o is not None for o in get_panel_outlines(segments))


def keep_before_copy(segments_file: Path, before_file: Path) -> dict[str, Any] | None:
    """Keep a copy of a page's segments as they are before it is given outlines.

    The copy is what says, afterwards, how the panels changed. It is made once: tracing
    a page a second time, to correct its outlines, must not replace the true "before"
    with segments that already have outlines.

    Args:
        segments_file: The page's panel segments file.
        before_file: Where the copy is kept.

    Returns:
        The segments as they were before the page had outlines, or None if that is not
        known: the page already has outlines and no copy was ever kept.

    """
    segments = _read_segments(segments_file)
    if segments is not None and not _has_outlines(segments):
        before_file.parent.mkdir(parents=True, exist_ok=True)
        before_file.write_text(json.dumps(segments))
        return segments

    return _read_segments(before_file)


def _git_changes(repo: Path) -> list[str]:
    """Return a git repository's uncommitted changes, one line each; empty if none."""
    if not (repo / ".git").exists():
        return []
    status = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "status", "--short"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in status.stdout.splitlines() if line.strip()]


def _print_uncommitted(comics_database: ComicsDatabase, volume: int) -> None:
    """Say what is changed and not committed in the data repositories under git."""
    data_repos = {
        "panel tags": comics_database.get_fantagraphics_panel_segments_root_dir().parent
        / PANEL_TAGS_DIRNAME,
        "OCR prelim": Path(
            comics_database.get_fantagraphics_restored_ocr_prelim_volume_dir(volume)
        ).parent,
    }
    print("\nNothing was committed. Changed and not committed:")
    for name, repo in data_repos.items():
        changes = _git_changes(repo)
        print(f'  {name}, "{repo}": {len(changes) or "nothing"}')
        for line in changes:
            print(f"    {line}")


@dataclass(frozen=True, slots=True)
class OutlinedPage:
    """A page to give outlines to, and where its files are."""

    volume: int
    page_str: str
    srce_file: Path
    override_files: PanelOverrideFiles
    segments_file: Path
    before_file: Path
    # Where the list of pages that may want outlines is; None for no list.
    tags_root: Path | None = None

    @property
    def outlines_file(self) -> Path:
        """The page's outlines override."""
        return self.override_files.outlines_file

    @property
    def bounds_file(self) -> Path:
        """The page's bounds override, which it may not have as well as outlines."""
        return self.override_files.bounds_file

    @property
    def panel_order_file(self) -> Path:
        """The page's hand-chosen panel order, which its segments are numbered in."""
        return self.override_files.panel_order_file


def read_panel_order(page: OutlinedPage, panels: int) -> list[int] | None:
    """Return the order a page's panels are numbered in by hand, if it has one.

    The segments made from the outlines are numbered in it, so what is said about how the
    panels changed has to be too. An order that does not fit the trace would only fail
    when the segments are made, after the outlines were written: it is checked first.

    Args:
        page: The page.
        panels: How many panels the page is traced as having.

    Returns:
        The 1-based panel numbers, as reading order gives them, in the order they are to
        be numbered; or None if the page has no panel order file.

    Raises:
        ValueError: The file is not a list of the numbers 1 to `panels`, each once.

    """
    order_file = page.panel_order_file
    if not order_file.is_file():
        return None

    try:
        order = read_panel_order_override(order_file)
    except ValueError as e:
        msg = f'The page\'s panel order, "{order_file}", cannot be read: {e}'
        raise ValueError(msg) from e
    if sorted(order) != list(range(1, panels + 1)):
        msg = (
            f'The page\'s panel order, "{order_file}", is {order}: that does not number'
            f" {panels} panels, each once. Correct it, or move it out of the directory."
        )
        raise ValueError(msg)
    return order


def get_traced_panels(
    outlines: Sequence[Sequence[Sequence[int]]], panel_order: Sequence[int] | None
) -> list[RawPanel]:
    """Return the boxes of a trace, numbered as the segments made from it would be.

    For a dry run, which makes no segments: making them applies the page's own order.

    Args:
        outlines: The traced outlines, in reading order.
        panel_order: The page's own order (see `read_panel_order`), or None.

    Returns:
        Each outline's box, in the order the segments would number them.

    """
    boxes: list[RawPanel] = [get_outline_box(outline) for outline in outlines]
    if panel_order is None:
        return boxes
    return list(apply_panel_order_override(boxes, panel_order))


def _find_outlined_page(
    comics_database: ComicsDatabase, titles: list[str], volume: int, page_str: str, work_dir: Path
) -> OutlinedPage:
    srce_file, override_files = find_page(comics_database, titles, volume, page_str)
    segments_dir = Path(comics_database.get_fantagraphics_panel_segments_volume_dir(volume))
    return OutlinedPage(
        volume,
        page_str,
        srce_file,
        override_files,
        segments_dir / f"{page_str}.json",
        get_before_file(work_dir, volume, page_str),
        get_tags_root(comics_database),
    )


def is_on_outline_list(page: OutlinedPage) -> bool:
    """Return whether a page is on the list of pages that may want outlines."""
    if page.tags_root is None:
        return False
    ranked_file = page.tags_root / RANKED_LIST_FILE
    key = (page.volume, page.page_str)
    return ranked_file.is_file() and any(
        (int(row["volume"]), row["page"]) == key for row in read_list(ranked_file)
    )


def take_off_outline_list(page: OutlinedPage) -> int | None:
    """Take a page that has been given outlines off the list of pages that may want them.

    The list is what is left to decide, and the page is decided. A survey would leave it
    out too, but one is minutes long and is not run after every page.

    Args:
        page: The page.

    Returns:
        How many pages are left on the list, or None if the page was not on it or there
        is no list.

    """
    if page.tags_root is None or not is_on_outline_list(page):
        return None
    return take_off_lists(
        page.tags_root / RANKED_LIST_FILE,
        page.tags_root / BY_VOLUME_LIST_FILE,
        [(page.volume, page.page_str)],
    )


def get_follow_through_override(page: OutlinedPage, segments: dict[str, Any] | None) -> Path | None:
    """Return the override that gave a page the panels the follow-through brings into step.

    That is the page's outlines override if its segments have outlines, which this command
    made. Otherwise it is the page's bounds override: boxes drawn by hand on a copy of the
    page, which change its panels as much as outlines can and leave the same things behind.

    Args:
        page: The page.
        segments: The page's segments, or None if it has none.

    Returns:
        The override, or None if the page has neither, and there is nothing to follow.

    """
    if _has_outlines(segments):
        return page.outlines_file
    if segments is not None and page.bounds_file.is_file():
        return page.bounds_file
    return None


def _read_tag_panels(tags_file: Path | None) -> list[dict[str, Any]] | None:
    if tags_file is None or not tags_file.is_file():
        return None
    return json.loads(tags_file.read_text())["panels"]


def get_title_tag_files(
    comics_database: ComicsDatabase, title: str, tags_root: Path
) -> list[tuple[Path, Path]]:
    """Return each body page of a title's segments file and panel tags file.

    Found as `barks-ocr-panel-tags` finds them when it rebuilds a title's contact sheet, so
    that `find_out_of_step_pages` sees the pages it will read.

    Args:
        comics_database: The comics database.
        title: The title.
        tags_root: Where the panel tags are kept.

    Returns:
        A segments file and a tags file per body page, in story order. Either need not exist.

    """
    comic = comics_database.get_comic_book(title)
    volume_dir = tags_root / comics_database.get_fantagraphics_volume_title(
        comics_database.get_fanta_volume_int(title)
    )
    return [
        (segments_file, volume_dir / segments_file.name)
        for segments_file in comic.get_srce_panel_segments_files([PageType.BODY])
    ]


def _is_same_file(a: Path, b: Path) -> bool:
    return a == b or (a.exists() and b.exists() and a.samefile(b))


def find_out_of_step_pages(
    title_files: Sequence[tuple[Path, Path]], own_segments_file: Path
) -> list[str]:
    """Return the other pages of a title whose panel tags are out of step with its segments.

    Jev scores a page and then rebuilds the contact sheet of its whole title, which reads
    every page's tags and stops at the first whose boxes are not its segments' boxes: a page
    given new panels whose follow-through has not been run. The page being followed through
    is left out, as its own tags step brings it into step before Jev is asked.

    Args:
        title_files: Each page's segments file and tags file (see `get_title_tag_files`).
        own_segments_file: The segments file of the page being followed through.

    Returns:
        The out-of-step pages' numbers, as their files name them. A page with no tags file
        is in step: the sheet makes its rows from the segments.

    """
    out_of_step = []
    for segments_file, tags_file in title_files:
        if _is_same_file(segments_file, own_segments_file) or not tags_file.is_file():
            continue
        tag_panels = _read_tag_panels(tags_file) or []
        segments = _read_segments(segments_file)
        if segments is None or [panel["box"] for panel in tag_panels] != segments["panels"]:
            out_of_step.append(segments_file.stem)
    return out_of_step


def get_tags_changes(tags_file: Path | None, new_panels: Sequence[RawPanel]) -> PanelChanges | None:
    """Work out how a page's panels changed from its panel tags' boxes.

    Until the tags step moves them, the panel tags hold the page's old boxes, and they are
    the only record of them a page given new bounds by hand has.

    Args:
        tags_file: The page's panel tags file, or None if it has none.
        new_panels: The page's boxes as they are, each ``[x, y, w, h]``.

    Returns:
        The changes, or None if that is not known: there are no tags, or they are already
        on the new boxes, which says nothing of what the page had before.

    """
    tag_panels = _read_tag_panels(tags_file)
    if tag_panels is None:
        return None
    old_panels = [panel["box"] for panel in tag_panels]
    if [list(box) for box in old_panels] == [list(box) for box in new_panels]:
        return None
    return get_panel_changes(old_panels, new_panels)


def count_panels_without_scores(tags_file: Path | None) -> int:
    """Return how many of a page's panels Jev has not scored.

    Both of Jev's questions count: the silhouette score, and which things the panel shows.
    The tags step clears both for a panel made whole from pieces.

    Args:
        tags_file: The page's panel tags file, or None if it has none.

    Returns:
        The number of panels missing either answer; 0 if there are no tags.

    """
    return sum(
        1
        for panel in _read_tag_panels(tags_file) or []
        if panel["tags"].get("silhouette", {}).get("jev_score") is None
        or not panel["tags"].get("things", {}).get("jev")
    )


@dataclass(frozen=True, slots=True)
class StillOwed:
    """What a page's follow-through leaves to be done, as it found it.

    Attributes:
        re_bounded: The page was given new bounds by hand, not outlines.
        on_list: The page is on the list of pages that may want outlines.
        without_scores: How many of its panels Jev has not scored.
        is_renumbered: Whether its panels were renumbered, or None if that is not known.
        search_index: The search index was rebuilt in this run.
        jev_held_for: The other pages of its title whose panel tags are out of step, for
            which Jev, asked for, was held back.
        dropped: The old numbers of the panels whose tags were dropped, if the list of
            things in panels was not written again since.

    """

    re_bounded: bool
    on_list: bool
    without_scores: int
    is_renumbered: bool | None
    search_index: bool
    jev_held_for: tuple[str, ...] = ()
    dropped: tuple[int, ...] = ()


def _jev_commands(repos: Repos, tagged: TaggedPage, *, force: bool) -> list[str]:
    """Return the two commands that ask Jev about a page, as they could be typed."""
    return [
        Step(
            STEP_JEV,
            "",
            _uv_run(
                repos.ocr,
                tool,
                "jev",
                "--title",
                tagged.title,
                "--page",
                str(int(tagged.page_str)),
                *(("--force",) if force else ()),
            ),
            repos.ocr,
        ).command
        for tool in ("barks-ocr-panel-tags", "barks-ocr-panel-things")
    ]


def get_still_to_do(
    page: OutlinedPage, tagged: TaggedPage, repos: Repos, owed: StillOwed
) -> list[str]:
    """Say what is still to be done for a page after its follow-through, and how.

    Args:
        page: The page.
        tagged: Where its panel tags are and the comic it is built in.
        repos: Where the repositories are.
        owed: What the follow-through left.

    Returns:
        One entry for each thing, with the commands that do it; empty if nothing is owed.

    """
    todo = []
    if owed.re_bounded and owed.on_list:
        todo.append(
            "It is still on the list of pages that may want outlines. Say why it stays as"
            " boxes, and it leaves the list:\n"
            f'  just outline-no {page.volume} {int(page.page_str)} --note "re-bounded: <why>"'
        )
    if owed.jev_held_for and tagged.title:
        commands = [
            *(
                f"just outline-page {tagged.volume} {int(page_str)} --follow-through"
                for page_str in owed.jev_held_for
            ),
            *_jev_commands(repos, tagged, force=True),
        ]
        todo.append(
            f"Jev was held back: the panel tags of page {', '.join(owed.jev_held_for)} of"
            f' "{tagged.title}" are out of step with its segments, and Jev stops at them.'
            " Follow each through, then ask Jev about this page (billed):\n"
            + "\n".join(f"  {command}" for command in commands)
        )
    elif owed.without_scores and tagged.title:
        todo.append(
            f"{owed.without_scores} of its panels have no Jev scores. Ask Jev about them (billed):"
            " without --force, only the panels with no scores are asked.\n"
            + "\n".join(f"  {command}" for command in _jev_commands(repos, tagged, force=False))
        )
    elif owed.dropped:
        # Jev writes the list again when it is asked, and here there is nothing to ask it.
        command = " ".join(_uv_run(repos.ocr, "barks-ocr-panel-things", "list"))
        todo.append(
            f"Old panel {_numbers(owed.dropped)} may still be in the list of things in panels."
            f" Write the list again (it is not billed), once, after the last page:\n"
            f"  {command}"
        )
    if not owed.search_index and owed.is_renumbered is not False:
        why = (
            "Its panels were renumbered: search shows their old numbers"
            if owed.is_renumbered
            else "If its panels were renumbered, search shows their old numbers"
        )
        todo.append(
            f"{why} until the search index is rebuilt. That takes minutes, and one rebuild"
            f" serves every page, so run it once, after the last page:\n"
            f"  cd {repos.ocr} && just create-index --tag"
        )
    return todo


def _print_still_to_do(todo: Sequence[str]) -> None:
    if not todo:
        print("\nNothing else is owed for this page.")
        return
    print("\nStill to do for this page:")
    for number, thing in enumerate(todo, start=1):
        print(f"{number}. {thing}")


def _trace(  # noqa: PLR0913 -- the first step's inputs, all distinct.
    page: OutlinedPage,
    work_dir: Path,
    *,
    panels: int,
    image_file: Path | None,
    force: bool,
    dry_run: bool,
) -> int:
    """Do the first step: trace the page, make its segments again, say what changed."""
    if page.bounds_file.is_file():
        print(
            f'The page has a bounds override, "{page.bounds_file}". A page cannot have that'
            f" and outlines: move it out of the directory first, and delete it once the"
            f" outlines have been looked at."
        )
        return 1
    try:
        panel_order = read_panel_order(page, panels)
    except ValueError as e:
        print(str(e))
        return 1

    before = (
        _read_segments(page.segments_file)
        if dry_run
        else keep_before_copy(page.segments_file, page.before_file)
    )
    try:
        outlines = write_page_outlines(
            page.srce_file,
            page.override_files,
            expected_panels=panels,
            image_file=image_file,
            force=force,
            dry_run=dry_run,
        )
    except OutlinesNotWrittenError as e:
        print(str(e))
        return 1

    if panel_order is not None:
        print(
            f'Numbered in the page\'s own order, from "{page.panel_order_file}":'
            f" {', '.join(str(number) for number in panel_order)}."
        )
    if dry_run:
        new_panels = get_traced_panels(outlines, panel_order)
        print("\nDry run: nothing was written. As traced:")
    else:
        step = Step(
            "panels",
            "make the page's segments again from its outlines",
            _uv_run(
                _own_repo(),
                "barks-batch-panel-bounds",
                "--work-dir",
                str(work_dir / PANEL_BOUNDS_WORK_SUBDIR),
                "--volume",
                str(page.volume),
                "--fanta-page",
                str(int(page.page_str)),
                "--force",
            ),
            _own_repo(),
        )
        code = run_steps([step], run_command, dry_run=False)
        if code != 0:
            return code
        segments = _read_segments(page.segments_file)
        if not _has_outlines(segments):
            print(f'\n"{page.segments_file}" has no outlines after being made again.')
            return 1
        assert segments is not None
        new_panels = segments["panels"]
        print(f'\nWrote "{page.outlines_file}" and "{page.segments_file}".')
        left = take_off_outline_list(page)
        if left is not None:
            print(f"Taken off the list of pages that may want outlines: {left} are left on it.")

    if before is None:
        print("How the panels changed is not known: there were no segments before.")
    else:
        print(get_panel_changes(before["panels"], new_panels).describe())

    volume, number = page.volume, int(page.page_str)
    print(
        f"\nLook at the outlines before anything is built on them:\n"
        f"  just show-panel-bounds {volume} {page.page_str}\n"
        f"Then bring everything else into step:\n"
        f"  just outline-page {volume} {number} --follow-through --dry-run   # what it will do\n"
        f"  just outline-page {volume} {number} --follow-through"
    )
    return 0


def _own_repo() -> Path:
    """Return this repository's root: src/barks_comic_building/restore/ is three below it."""
    return Path(__file__).resolve().parents[3]


def _get_outline_changes(
    page: OutlinedPage, tags_file: Path | None, new_panels: Sequence[RawPanel]
) -> tuple[PanelChanges | None, bool]:
    """Work out how a page's panels changed when it was given its outlines.

    The panel tags know best until the tags step moves them. The copy of the segments from
    before the page had outlines is older than they are if it was outlined, followed through
    and then outlined again, and a panel can have had another number in it.

    Args:
        page: The page.
        tags_file: Its panel tags file, or None if it has none.
        new_panels: Its boxes as they are, each ``[x, y, w, h]``.

    Returns:
        The changes, or None if they are not known, and whether the panel tags are on the
        new panels already.

    """
    changes = get_tags_changes(tags_file, new_panels)
    if changes is not None:
        return changes, False
    before = _read_segments(page.before_file)
    is_followed = _read_tag_panels(tags_file) is not None
    return (None if before is None else get_panel_changes(before["panels"], new_panels)), (
        is_followed
    )


def _get_drop_refusal(changes: PanelChanges, drop_panels: frozenset[int]) -> str:
    """Return why the follow-through may not go on, or empty if it may."""
    if still_there := sorted(drop_panels - {*changes.lost, *changes.merged}):
        return (
            f"--drop-panels names old {_numbers(still_there)}, which the page still has, or"
            f" never had."
        )
    if lost := sorted(set(changes.lost) - drop_panels):
        return (
            f"a panel the page had is nowhere on it now, and its tags, lettering and notes"
            f" have nowhere to go. Correct the outlines first. Only if it is a drawing that is"
            f" no part of the story, add --drop-panels"
            f" {','.join(map(str, sorted({*lost, *drop_panels})))}."
        )
    return ""


def _follow_through(  # noqa: PLR0913 -- the second step's inputs, all distinct.
    comics_database: ComicsDatabase,
    page: OutlinedPage,
    *,
    jev: bool,
    search_index: bool,
    figures_checked: bool,
    skip: frozenset[str],
    dry_run: bool,
    drop_panels: frozenset[int] = frozenset(),
) -> int:
    """Do the second step: bring everything that used the page's old panels into step."""
    segments = _read_segments(page.segments_file)
    override = get_follow_through_override(page, segments)
    if segments is None or override is None:
        print(
            f'"{page.segments_file}" has no outlines, and the page has no bounds override.'
            f" Give the page outlines first: run this without --follow-through, with"
            f' --panels. Or give it new bounds, as "{page.bounds_file}", and make its'
            f" segments again."
        )
        return 1
    if override.is_file() and override.stat().st_mtime > page.segments_file.stat().st_mtime:
        print(
            f'"{override}" is newer than "{page.segments_file}": make the'
            f" segments again first, with just panels {page.volume} -p"
            f" {int(page.page_str)} --force."
        )
        return 1

    title, _comic_page = get_title_from_volume_page(comics_database, page.volume, page.page_str)
    tagged = get_tagged_page(page.volume, page.page_str, title)
    tags_file = (
        None
        if page.tags_root is None
        else page.tags_root
        / comics_database.get_fantagraphics_volume_title(tagged.volume)
        / f"{tagged.page_str}.json"
    )

    re_bounded = override == page.bounds_file
    if re_bounded:
        changes = get_tags_changes(tags_file, segments["panels"])
        print(
            "The page has new bounds. How its panels changed is said by the tags step, which"
            " pairs the panel tags' old boxes with the new ones."
            if changes is None
            else "The page has new bounds. Against its panel tags' boxes: "
            + changes.describe(drop_panels)
        )
    else:
        changes, is_followed = _get_outline_changes(page, tags_file, segments["panels"])
        if changes is None:
            print("How the panels changed is not known: this command did not make the outlines.")
        elif is_followed:
            print(f"The panel tags are on the new panels. {changes.describe(changes.lost)}")
        else:
            print(changes.describe(drop_panels))
            if refusal := _get_drop_refusal(changes, drop_panels):
                print(f"Nothing was run: {refusal}")
                return 1

    if tagged.volume != page.volume:
        print(
            f'"{title}" is a one-pager: it is tagged as Vol. {tagged.volume} page'
            f' {tagged.page_str} and built in "{tagged.title}".'
        )
    repos = Repos.beside(_own_repo())
    is_renumbered = None if changes is None else changes.is_renumbered
    # Only Jev reads the title's other pages, so only a run that asks for it looks at them.
    jev_held_for = (
        tuple(
            find_out_of_step_pages(
                get_title_tag_files(comics_database, tagged.title, page.tags_root),
                page.segments_file,
            )
        )
        if jev and tagged.title and page.tags_root is not None
        else ()
    )
    steps = get_follow_through_steps(
        tagged.volume,
        tagged.page_str,
        tagged.title,
        repos,
        is_renumbered=is_renumbered,
        jev=jev,
        search_index=search_index,
        figures_checked=figures_checked,
        skip=skip,
        jev_held_for=jev_held_for,
        drop_panels=drop_panels,
    )
    code = run_steps(steps, run_command, dry_run=dry_run)
    if code == 0 and not dry_run:
        owed = StillOwed(
            re_bounded=re_bounded,
            on_list=is_on_outline_list(page),
            without_scores=count_panels_without_scores(tags_file),
            is_renumbered=is_renumbered,
            search_index=search_index,
            jev_held_for=jev_held_for,
            dropped=() if jev and not jev_held_for else tuple(sorted(drop_panels)),
        )
        _print_still_to_do(get_still_to_do(page, tagged, repos, owed))
        _print_uncommitted(comics_database, page.volume)
    return code


def _parse_drop_panels(drop_panels_str: str) -> frozenset[int]:
    numbers = [number.strip() for number in drop_panels_str.split(",") if number.strip()]
    if not all(number.isdecimal() for number in numbers):
        msg = f'--drop-panels takes panel numbers, such as 8 or 7,8, not "{drop_panels_str}".'
        raise typer.BadParameter(msg)
    return frozenset(int(number) for number in numbers)


app = typer.Typer()


@app.command(help="Give a page panel outlines, then bring what used its old panels into step")
def main(  # noqa: PLR0913
    work_dir: Path = typer.Option(  # noqa: B008
        ..., help="The restore work directory, as the justfile gives it."
    ),
    volume: int = typer.Option(..., "--volume", "-v", help="Fanta volume."),
    fanta_page: int = typer.Option(..., "--fanta-page", "-p", help="Fanta volume page.", min=1),
    panels: int | None = typer.Option(
        None,
        "--panels",
        "-n",
        min=1,
        help="First step: how many panels the page has. A trace that finds another"
        " number is not written.",
    ),
    image_file: Path | None = typer.Option(  # noqa: B008
        None,
        "--image",
        help="First step: a copy of the page to trace in its place, the same size, with a"
        " gutter painted back where a drawing crosses it. It is kept beside the outlines"
        " and used again without being given.",
    ),
    force: bool = typer.Option(
        default=False, help="First step: replace an outlines override that is already there."
    ),
    follow_through: bool = typer.Option(
        default=False,
        help="Second step: bring the panel tags, OCR, built comic, reader and wiki into step,"
        " for a page given outlines or new bounds.",
    ),
    jev: bool = typer.Option(
        default=False, help="Second step: also ask Jev again about the page. It is billed."
    ),
    search_index: bool = typer.Option(
        default=False,
        help="Second step: also tag the entities again and rebuild the search index. It"
        " takes minutes, and is owed once after pages whose panels were renumbered.",
    ),
    figures_checked: bool = typer.Option(
        default=False,
        help="Second step: the wiki's figures that named a renumbered panel have been"
        " corrected, so rebuild its index without stopping for them.",
    ),
    drop_panels_str: str = typer.Option(
        "",
        "--drop-panels",
        help="Second step: panels that are gone from the page and were never part of the"
        " story, by their old numbers, e.g. 8. Their panel tags are left out. One with"
        " lettering or a label is not dropped.",
    ),
    skip_str: str = typer.Option(
        "",
        "--skip",
        help="Second step: steps to leave out, e.g. build,search. Of: "
        + ", ".join(SKIPPABLE_STEPS)
        + ".",
    ),
    dry_run: bool = typer.Option(
        default=False, help="Say what would be done, and write and run nothing."
    ),
    log_level_str: LogLevelArg = "INFO",
) -> None:
    init_logging(APP_LOGGING_NAME, "barks-cmds.log", log_level_str)

    skip = frozenset(name.strip() for name in skip_str.split(",") if name.strip())
    if unknown := sorted(skip - set(SKIPPABLE_STEPS)):
        msg = f"--skip takes {', '.join(SKIPPABLE_STEPS)}, not {', '.join(unknown)}."
        raise typer.BadParameter(msg)
    if not follow_through and panels is None:
        msg = "Give --panels N to trace the page, or --follow-through once it has outlines."
        raise typer.BadParameter(msg)
    if follow_through and (panels is not None or image_file is not None or force):
        msg = "--panels, --image and --force belong to the first step, not --follow-through."
        raise typer.BadParameter(msg)
    drop_panels = _parse_drop_panels(drop_panels_str)
    if drop_panels and not follow_through:
        msg = "--drop-panels belongs to --follow-through, not the first step."
        raise typer.BadParameter(msg)

    page_str = get_page_str(fanta_page)
    comics_database, titles = get_comic_titles(str(volume), "")
    titles += [ENUM_TO_STR_TITLE[title] for title in one_pagers_on_pages([volume], {page_str})]
    page = _find_outlined_page(comics_database, titles, volume, page_str, work_dir)
    logger.debug(f"Page: {page}.")

    if follow_through:
        code = _follow_through(
            comics_database,
            page,
            jev=jev,
            search_index=search_index,
            figures_checked=figures_checked,
            skip=skip,
            dry_run=dry_run,
            drop_panels=drop_panels,
        )
    else:
        assert panels is not None
        code = _trace(
            page,
            work_dir,
            panels=panels,
            image_file=image_file,
            force=force,
            dry_run=dry_run,
        )
    sys.exit(code)


if __name__ == "__main__":
    app()
