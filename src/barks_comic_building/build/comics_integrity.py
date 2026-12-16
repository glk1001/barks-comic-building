# This module reports its findings to stdout by design - they are the program's output,
# not logging - so `print` is not a debugging leftover here. `artifact_renaming.py`
# carries the same suppression for the same reason.
# ruff: noqa: T201
import json
import re
import stat
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from barks_build_comic_images.consts import (
    DEST_NON_IMAGE_FILES,
    DEST_SRCE_MAP_FILENAME,
    SUMMARY_FILENAME,
)
from barks_fantagraphics.barks_titles import ENUM_TO_STR_TITLE, Titles
from barks_fantagraphics.censorship_fixes import (
    CENSORSHIP_FIXES_CSV,
    CensorshipFixesError,
    CensorshipFixRow,
    CensorshipStoryPages,
    censorship_fix_pages,
    censorship_story_pages,
    read_censorship_fixes,
    resolve_censorship_story,
    story_page_offsets,
    story_page_offsets_disagree,
)
from barks_fantagraphics.comic_book import ComicBook, get_page_str, get_total_num_pages
from barks_fantagraphics.comic_book_info import (
    NON_COMIC_TITLES,
    SYNTHETIC_TITLES,
    get_collection_page_nums,
    get_located_one_pagers,
    get_one_pager_fanta_vol_and_page,
)
from barks_fantagraphics.comics_consts import (
    BARKS_ROOT_DIR,
    BOUNDED_SUBDIR,
    IMAGES_SUBDIR,
    JSON_METADATA_FILENAME,
    PNG_FILE_EXT,
    RESTORABLE_PAGE_TYPES,
    THE_CHRONOLOGICAL_DIR,
    THE_CHRONOLOGICAL_DIRS_DIR,
    THE_COMICS_DIR,
    THE_YEARS_COMICS_DIR,
)
from barks_fantagraphics.comics_database import ComicsDatabase, TitleNotFoundError
from barks_fantagraphics.comics_utils import (
    get_relpath,
    get_safe_title,
    get_timestamp,
    get_timestamp_as_str,
)
from barks_fantagraphics.fanta_comics_info import (
    FIRST_VOLUME_NUMBER,
    HAND_RESTORED_PAGES,
    HAND_RESTORED_TITLES,
    LAST_VOLUME_NUMBER,
    SERIES_MISC,
)
from barks_fantagraphics.page_classes import SrceAndDestPages
from barks_fantagraphics.pages import (
    SrceDependency,
    get_full_srce_filepath,
    get_required_pages_in_order,
    get_restore_stage_dependencies,
    get_restored_srce_dependencies,
    get_sorted_srce_and_dest_pages,
)
from barks_fantagraphics.printed_pages import get_printed_page
from comic_utils.comic_consts import JPG_FILE_EXT, JSON_FILE_EXT, SVG_FILE_EXT
from comic_utils.panel_segmentation import (
    get_panel_segments_finding_msg,
    read_panel_order_override,
    validate_panel_segments,
)
from comic_utils.pil_image_utils import get_image_size
from comic_utils.sys_utils import get_hash_str
from loguru import logger
from PIL import Image

from barks_comic_building.build.artifact_renaming import run_artifact_rename_fix
from barks_comic_building.build.collection_sources import (
    FixesPairError,
    original_scan_source,
    upscayled_scan_source,
)
from barks_comic_building.build.collection_staging import (
    derived_image_slots,
    is_staged_copy,
    original_scan_slot,
)
from barks_comic_building.build.panel_override_checks import (
    OverrideFinding,
    find_bad_outlines,
    find_overrides_of_another_page,
    find_unread_overrides,
)
from barks_comic_building.build.stage_covers import (
    get_staged_links_by_title as get_cover_staged_links,
)
from barks_comic_building.build.stage_one_pagers import (
    get_home_pages as get_one_pager_home_pages,
)
from barks_comic_building.build.stage_one_pagers import (
    get_staged_links_by_title as get_one_pager_staged_links,
)
from barks_comic_building.build.utils import (
    COMIC_LOAD_ERRORS,
    TIMESTAMP_SEPS,
    MaxTimestamp,
    ZipOutOfDateErrors,
    ZipSymlinkOutOfDateErrors,
    check_zip_freshness,
    check_zip_symlink_freshness,
    dating_dependencies,
    error_summary,
    fold_max,
    get_file_out_of_date_with_other_file_msg,
    get_file_out_of_date_wrt_max_timestamp_msg,
    is_stale,
    quiet_panel_bbox_height_warnings,
    walk_srce_dependency_chain,
)
from barks_comic_building.restore.image_checks import (
    MIN_SCAN_CORRELATION,
    get_check_thumbnail,
    get_thumbnail_correlation,
)
from barks_comic_building.restore.image_io import read_png_metadata
from barks_comic_building.restore.page_state import get_upscaler_used
from barks_comic_building.restore.restore_ledger import LEDGER_FILENAME as RESTORE_LEDGER_FILENAME
from barks_comic_building.restore.upscale_image import DEFAULT_UPSCALER
from barks_comic_building.restore.upscale_image import LIBRARY_SCALE as UPSCALE_SCALE
from barks_comic_building.restore.upscale_ledger import LEDGER_FILENAME as UPSCALE_LEDGER_FILENAME
from barks_comic_building.restore.upscale_recipe import get_current_recipe
from barks_comic_building.restore.upscale_state import RECIPE_ID_KEY as UPSCALE_RECIPE_ID_KEY

ERROR_MSG_PREFIX = "ERROR: "
BLANK_ERR_MSG_PREFIX = f"{' ':<{len(ERROR_MSG_PREFIX)}}"
WARNING_MSG_PREFIX = "WARNING: "
BLANK_WARN_MSG_PREFIX = f"{' ':<{len(WARNING_MSG_PREFIX)}}"

RESTORE_LEDGER_FILE = BARKS_ROOT_DIR / RESTORE_LEDGER_FILENAME
UPSCALE_LEDGER_FILE = BARKS_ROOT_DIR / UPSCALE_LEDGER_FILENAME

# Ceiling for *ordinary* added fixes pages - real pages appended past the end of a
# volume (e.g. volume 1's 251-268). The synthetic collections' staged pages are not
# covered by this band: they are validated against `get_collection_page_nums`, which
# tracks the collection tables automatically.
MAX_EXTRA_FIXES_PAGE_NUM = 300

STORIES_WITH_NON_BARKS_SCRIPTS_THAT_ARE_OK = {
    Titles.VICTORY_GARDEN_THE,
    Titles.TOO_MANY_PETS,
    Titles.CRAZY_QUIZ_SHOW_THE,
    Titles.PIZEN_SPRING_DUDE_RANCH,
    Titles.MASTER_GLASSER_THE,
    Titles.LEMONADE_FLING_THE,
    Titles.DUCK_LUCK,
    Titles.BOXED_IN,
    Titles.MATTER_OF_FACTORY_A,
    Titles.TOYLAND,  # cspell:disable-line
}

# Titles with no intro inset image of their own: the non-comic articles, plus the
# synthetic collections ("All One-Pagers", "All Covers"), which are assembled from
# other titles' pages rather than being real Barks stories.
TITLES_WITHOUT_INSETS = frozenset(NON_COMIC_TITLES) | frozenset(SYNTHETIC_TITLES)


def _as_str(timestamp: float) -> str:
    """Render a timestamp for a finding, in the one format every finding uses."""
    return get_timestamp_as_str(timestamp, *TIMESTAMP_SEPS)


# What a zip or a symlink is stale against when it is the newest dest file, which is
# named by its timestamp alone.
_MAX_DEST_REFERENCE = "the max dest file timestamp:"


def _stale_artifact_msg(  # noqa: PLR0913
    title: str,
    what: str,
    path: Path | None,
    reference: str,
    timestamp: float,
    reference_timestamp: float,
) -> str:
    """Describe a built artifact that is older than something it was built from.

    The one layout for the zip and both its symlinks, against the source and against the
    dest. It was written out four times, each a chance for one to drift from the rest.

    Args:
        title: The title the artifact belongs to.
        what: What the artifact is - "zip file", "series symlink".
        path: The artifact.
        reference: What it is older than, as the rest of "is out of date with ...".
        timestamp: The artifact's timestamp.
        reference_timestamp: The timestamp it should not be older than.

    Returns:
        The multi-line message.

    """
    return (
        f'{ERROR_MSG_PREFIX}For "{title}", the {what}\n'
        f'{BLANK_ERR_MSG_PREFIX}"{path}"\n'
        f"{BLANK_ERR_MSG_PREFIX}is out of date with {reference}\n"
        f"{BLANK_ERR_MSG_PREFIX}'{_as_str(timestamp)}' < '{_as_str(reference_timestamp)}'."
    )


class AddedFixesFault(StrEnum):
    """Why an added fixes page - one with no original scan behind it - is not valid."""

    NOT_NUMERIC = "not numeric"
    OUT_OF_RANGE = "out of range"
    UNUSED = "unused"


class FixesFault(StrEnum):
    """Why a file in a fixes tree does not belong there."""

    NOT_AN_IMAGE = "not an image"
    NOTE_WITHOUT_IMAGE = "note without image"
    IN_BOTH_TREES = "in both trees"
    ADDED_WITHOUT_ORIGINAL = "added without original"


@dataclass(frozen=True, slots=True)
class FixesTreeSpec:
    """One fixes tree's naming and pairing policy.

    The two trees differ only in these facts: what the tree is called in a message, which
    extensions a fix may use, and which other tree must not hold a fix for the same page.
    Everything else was duplicated - around 160 lines of it, which is how the two copies
    came to disagree about whether the upscayled tree's own directory is checked at all.
    """

    # How the tree is named in a message: "Fixes file" / "fixes", and the other tree.
    label: str
    tree_label: str
    conflicting_label: str
    allowed_exts: tuple[str, ...]


STANDARD_FIXES = FixesTreeSpec(
    label="Fixes file",
    tree_label="fixes",
    conflicting_label="upscayled fixes",
    allowed_exts=(JPG_FILE_EXT, PNG_FILE_EXT),
)

UPSCAYLED_FIXES = FixesTreeSpec(
    label="Upscayled fixes file",
    tree_label="upscayled fixes",
    conflicting_label="fixes",
    allowed_exts=(PNG_FILE_EXT,),
)

# A fixes note: a text file recording why the page beside it was fixed.
FIXES_NOTE_SUFFIX = "-fix.txt"


def _is_fixes_note(file: Path) -> bool:
    """Return whether a file is a `-fix.txt` note rather than a fixed image."""
    return file.name.endswith(FIXES_NOTE_SUFFIX)


def is_expected_subdir(name: str, spec: FixesTreeSpec) -> bool:
    """Return whether a subdirectory belongs in this fixes tree.

    Only `bounded`, and only in the standard tree, whose panel-bounds files live there.
    Every other directory is reported: a half-copied "042/" is not a fix, and neither is a
    `bounded` under the upscayled tree, where nothing writes one.

    Args:
        name: The subdirectory's name.
        spec: Which of the two trees it was found in.

    Returns:
        True if it belongs there and should be skipped rather than reported.

    """
    return spec is STANDARD_FIXES and name == BOUNDED_SUBDIR


def explain_as_added_page(
    fault: FixesFault, spec: FixesTreeSpec, added_fault: AddedFixesFault | None
) -> bool:
    """Return whether a fault should be worded as an invalid added page.

    Only the standard tree has an added-pages band, so only its faults may be described in
    terms of one. The upscayled tree decides whether a page may exist without an original
    by `is_fixes_special_case_added` instead, so quoting a page num range at it would point
    the reader at a rule that does not govern the file they are looking at.

    Args:
        fault: What is wrong with the file.
        spec: Which tree it was found in.
        added_fault: The standard tree's added-page verdict, if there is one.

    Returns:
        True to use the added-page wording, False for the plain missing-original wording.

    """
    return (
        fault is FixesFault.ADDED_WITHOUT_ORIGINAL
        and spec is STANDARD_FIXES
        and added_fault is not None
    )


@dataclass(frozen=True, slots=True)
class AddedPagePolicy:
    """Where one volume may have fixes pages with no original scan behind them.

    Built once per volume. An added page must be numbered either in the volume's
    ordinary extra-pages band (`num_fanta_pages + 1` up to `MAX_EXTRA_FIXES_PAGE_NUM`)
    or in its staged synthetic-collection range, and must be referenced by one of the
    volume's ini files.
    """

    num_fanta_pages: int
    collection_page_nums: frozenset[int]
    used_page_nums: frozenset[str]

    def classify(self, page_num_str: str) -> AddedFixesFault | None:
        """Say why an added page is not valid, or None if it is.

        Takes the stem rather than the path, so the policy can be checked with no
        filesystem at all.

        Args:
            page_num_str: The fixes file's stem.

        Returns:
            The fault, or None if the added page is valid.

        """
        if not page_num_str.isnumeric():
            return AddedFixesFault.NOT_NUMERIC

        page_num = int(page_num_str)
        in_extra_band = self.num_fanta_pages < page_num <= MAX_EXTRA_FIXES_PAGE_NUM
        if page_num not in self.collection_page_nums and not in_extra_band:
            return AddedFixesFault.OUT_OF_RANGE

        if page_num_str not in self.used_page_nums:
            return AddedFixesFault.UNUSED

        return None

    def collection_range_msg(self) -> str:
        """Return the staged-collection part of the page num range error message."""
        if not self.collection_page_nums:
            return ""

        return (
            f" or staged collection range"
            f" [{min(self.collection_page_nums)}..{max(self.collection_page_nums)}]"
        )


class CensorshipRowFault(StrEnum):
    """Why one censorship-fixes row does not agree with the story it names."""

    UNKNOWN_STORY = "unknown story"
    UNKNOWN_PAGE = "unknown page"
    WRONG_VOLUME = "wrong volume"
    WRONG_IMAGE = "wrong image"
    MISSING_IMAGE = "missing image"
    WRONG_PRINTED_PAGE = "wrong printed page"


@dataclass(frozen=True, slots=True)
class CensorshipRowFacts:
    """What one row claims, beside what its story and page actually say.

    Attributes:
        stored_volume: The volume the row gives.
        stored_image: The scan image the row gives, or "" for a whole-story row - or for
            a row whose page has no image to derive one from.
        stored_comic_page: The page within the story, or "" where the page has no
            number of its own.
        expected_volume: The volume the story is in, or None if it does not resolve.
        expected_image: The image that page was printed on, or None if the story has
            no such page.
        image_is_unnumbered_page: The image is one of the story's pages that carries no
            comic page number - its cover, splash, or front and back matter.
        stored_fanta_page: The printed book page the row gives, or "".
        expected_fanta_page: The page printed on the row's image, or "" if it has none.

    """

    stored_volume: int
    stored_image: str
    stored_comic_page: str
    expected_volume: int | None
    expected_image: str | None
    image_is_unnumbered_page: bool
    stored_fanta_page: str
    expected_fanta_page: str


def classify_censorship_row(facts: CensorshipRowFacts) -> CensorshipRowFault | None:
    """Say how a censorship-fixes row disagrees with its own story.

    The volume and the image are worked out from the story and the page within it, so a
    row that gives a different one has had a cell edited by hand and is now describing a
    page it does not mean. Both were wrong at some point, which is why both are checked.

    Two kinds of row name no page. One names no image either - a whole story censored
    out of its volume, where there is no single page to point at. The other names an
    image but no page because the page has no number: a cover, or back matter. Both are
    ordinary, and both still have to name the right volume.

    A row that names a page and no image is neither of those. The image is derived from
    the page, so a blank one is either a row nobody has run the derive tool over yet, or
    a page the story does not have - which is what the derive tool leaves blank. Since
    both the stored and the derived cell are then empty, that tool sees no disagreement,
    and this is the only check the typo reaches.

    The printed page is judged last, and against the row's own image, so a row with the
    wrong image reports that rather than a printed page that follows from it. A blank one
    is a fault as well as a wrong one, since a cover row's printed page is never derived
    from its comic page and so would otherwise never be filled in.

    Args:
        facts: What the row claims and what its story says.

    Returns:
        The fault, or None if the row agrees with itself.

    """
    if facts.expected_volume is None:
        return CensorshipRowFault.UNKNOWN_STORY

    if facts.stored_volume != facts.expected_volume:
        return CensorshipRowFault.WRONG_VOLUME

    if not facts.stored_comic_page:
        if not facts.stored_image:
            # A whole story censored out of its volume: no one page to point at.
            return None
        if not facts.image_is_unnumbered_page:
            return CensorshipRowFault.UNKNOWN_PAGE
    elif facts.stored_image != facts.expected_image:
        if facts.expected_image is None:
            # No expected image at all means the story has no such page, which is a
            # different mistake from naming the wrong image for a page it does have.
            fault = CensorshipRowFault.UNKNOWN_PAGE
        elif not facts.stored_image:
            # A page that exists and a cell nobody derived a value into yet.
            fault = CensorshipRowFault.MISSING_IMAGE
        else:
            fault = CensorshipRowFault.WRONG_IMAGE
        return fault

    return (
        CensorshipRowFault.WRONG_PRINTED_PAGE
        if facts.stored_fanta_page != facts.expected_fanta_page
        else None
    )


def duplicate_censorship_rows(rows: list[CensorshipFixRow]) -> list[tuple[CensorshipFixRow, int]]:
    """Return each row the CSV holds more than once, and how many copies it has.

    A whole duplicated row is always a mistake - a paste that landed twice, or the same
    fix written up again later. Two rows can legitimately share a page and even a panel,
    since a panel can need more than one correction, so it takes every cell matching to
    say a row is a copy rather than a second fix.

    Duplicates are invisible to every other check here: a copy of a correct row agrees
    with its story and with the fixes trees exactly as well as the original does, so
    nothing else in this file would ever report one.

    Args:
        rows: The rows, from `read_censorship_fixes`.

    Returns:
        One `(row, count)` pair per duplicated row, in the order the rows first appear.

    """
    return [(row, count) for row, count in Counter(rows).items() if count > 1]


class CensorshipCsvFault(StrEnum):
    """Why a fixed page and the censorship-fixes CSV do not agree."""

    NO_FIX_IMAGE = "no fix image"
    UNDOCUMENTED_FIX = "undocumented fix"


@dataclass(frozen=True, slots=True)
class CensorshipPageFacts:
    """What the CSV and the fixes trees say about one page of one volume.

    Attributes:
        cited_in_csv: The CSV records a fix for this page.
        has_edited_image: A fixes tree holds an image for it whose original scan also
            exists - an edit, rather than a page added to the volume.
        added_page_allowed: The database says this page was added to the volume on
            purpose, so the CSV may cite it even with no original scan behind it.
        page_is_non_comic: The page belongs to a title that is not a Barks comic - one
            of the volume's essays or articles.

    """

    cited_in_csv: bool
    has_edited_image: bool
    added_page_allowed: bool
    page_is_non_comic: bool


def classify_censorship_page(facts: CensorshipPageFacts) -> CensorshipCsvFault | None:
    """Say how a page and the censorship-fixes CSV disagree, or None if they agree.

    Every fix recorded in the CSV should have an edited image behind it, and every
    edited image should be recorded. The one asymmetry is an added page: a story
    Fantagraphics cut entirely comes back as pages with no original scan, so the CSV may
    cite one even though it is not an edit. The reverse does not follow - an added page
    nobody cited is an addition, not an undocumented fix, so it is not reported.

    A page of one of the volume's essays or articles is exempt from being recorded. The
    CSV is a record of what was changed in the comics; retouching a page of prose is a
    different kind of work and has never been listed. Citing one is still allowed - the
    exemption is from having to, not from being able to.

    Args:
        facts: What the CSV and the trees say about the page.

    Returns:
        The fault, or None if the two agree.

    """
    if facts.cited_in_csv and not (facts.has_edited_image or facts.added_page_allowed):
        return CensorshipCsvFault.NO_FIX_IMAGE

    if facts.has_edited_image and not facts.cited_in_csv and not facts.page_is_non_comic:
        return CensorshipCsvFault.UNDOCUMENTED_FIX

    return None


@dataclass(frozen=True, slots=True)
class FixesFileFacts:
    """What the filesystem says about one fixes file.

    Every I/O question the policy needs, answered by the caller. Bundling them is what
    lets `classify_fixes_file` be a pure function of the facts, so the ordering of the
    checks is visible in one place and testable as a table.
    """

    is_note: bool
    note_pair_present: bool
    original_exists: bool
    present_in_other_tree: bool
    added_page_allowed: bool


def is_second_of_fixes_pair(file: Path, spec: FixesTreeSpec) -> bool:
    """Return whether ``file`` is the ``.png`` of a page fixed in both extensions.

    Only the standard fixes tree can hold the pair - an upscayled fix is always a
    ``.png`` - and only its ``.png`` half answers True, so the pair is reported once.

    Args:
        file: A file in a fixes tree's images dir.
        spec: Which of the two trees it is in.

    Returns:
        True if a ``.jpg`` for the same page sits beside this ``.png``.

    """
    return (
        spec is STANDARD_FIXES
        and file.suffix == PNG_FILE_EXT
        and file.with_suffix(JPG_FILE_EXT).is_file()
    )


def classify_fixes_file(
    suffix: str, spec: FixesTreeSpec, facts: FixesFileFacts
) -> FixesFault | None:
    """Say why one file in a fixes tree does not belong there, or None if it does.

    Args:
        suffix: The file's extension.
        spec: The tree's policy.
        facts: What the filesystem says about the file.

    Returns:
        The fault, or None if the file is valid.

    """
    if facts.is_note:
        return None if facts.note_pair_present else FixesFault.NOTE_WITHOUT_IMAGE

    if suffix not in spec.allowed_exts:
        return FixesFault.NOT_AN_IMAGE

    if facts.present_in_other_tree:
        return FixesFault.IN_BOTH_TREES

    if not facts.original_exists and not facts.added_page_allowed:
        return FixesFault.ADDED_WITHOUT_ORIGINAL

    return None


def iter_fix_images(images_dir: Path, spec: FixesTreeSpec) -> Iterator[tuple[str, Path]]:
    """Yield the fixed images in one volume's fixes tree, as `(page num, file)`.

    Only the images: `-fix.txt` notes and the `bounded` subdirectory are skipped, using
    the same two predicates `check_fixes_tree` judges them by, so there is one idea of
    what a fix image is. Anything else that does not belong there is skipped here and
    reported by `check_fixes_tree`, whose job that is.

    Args:
        images_dir: The tree's images directory.
        spec: Which of the two trees, and the extensions it allows.

    Yields:
        Each image's page num and path, in name order.

    """
    for file in sorted(images_dir.iterdir()):
        if file.is_dir() or _is_fixes_note(file) or file.suffix not in spec.allowed_exts:
            continue
        yield file.stem, file


def _censorship_row_fault_msg(  # noqa: PLR0911 - one wording per fault
    fault: CensorshipRowFault, row: CensorshipFixRow, expected: CensorshipRowFacts
) -> str:
    """Word one row that disagrees with the story it names.

    Args:
        fault: How the row disagrees.
        row: The row as stored.
        expected: What its story and page say it should hold.

    Returns:
        The message, ready to print.

    """
    where = f'censorship fixes row for "{row.story}" page "{row.comic_page}"'

    if fault is CensorshipRowFault.UNKNOWN_STORY:
        return f"{ERROR_MSG_PREFIX}The {where} names no story this database knows."

    if fault is CensorshipRowFault.UNKNOWN_PAGE:
        if not row.comic_page:
            return (
                f'{ERROR_MSG_PREFIX}The {where} names image "{row.image}", which is not'
                f" a page of that story that could carry a fix without a page number."
            )
        return f"{ERROR_MSG_PREFIX}The {where} names a page that story does not have."

    if fault is CensorshipRowFault.MISSING_IMAGE:
        return (
            f"{ERROR_MSG_PREFIX}The {where} names no image, but that page was printed"
            f' on image "{expected.expected_image}".'
            f" Run `barks-censorship-csv` to fill the derived columns in."
        )

    if fault is CensorshipRowFault.WRONG_VOLUME:
        return (
            f"{ERROR_MSG_PREFIX}The {where} says volume {row.volume},"
            f" but that story is in volume {expected.expected_volume}."
        )

    if fault is CensorshipRowFault.WRONG_PRINTED_PAGE:
        stored = (
            f'says printed page "{row.fanta_page}"' if row.fanta_page else "gives no printed page"
        )
        actual = (
            f'is printed on page "{expected.expected_fanta_page}"'
            if expected.expected_fanta_page
            else "has no printed page"
        )
        return f'{ERROR_MSG_PREFIX}The {where} {stored}, but image "{row.image}" {actual}.'

    return (
        f'{ERROR_MSG_PREFIX}The {where} says image "{row.image}",'
        f' but that page was printed on image "{expected.expected_image}".'
    )


def _censorship_duplicate_row_msg(row: CensorshipFixRow, count: int) -> str:
    """Word one row the censorship-fixes CSV holds more than once.

    The whole row is printed back, since the story and page alone do not pick it out of
    the other rows for that page - the cell that tells them apart is the changed text.

    Args:
        row: The duplicated row.
        count: How many copies of it the CSV holds.

    Returns:
        The message, ready to print.

    """
    return (
        f"{ERROR_MSG_PREFIX}The censorship fixes CSV holds {count} identical rows for"
        f' "{row.story}" page "{row.comic_page}"; each fix belongs on one row.\n'
        f"{BLANK_ERR_MSG_PREFIX}Row: {','.join(row.as_cells())}"
    )


def _censorship_fault_msg(
    fault: CensorshipCsvFault, volume: int, page_num: str, fix_file: Path | None
) -> str:
    """Word one disagreement between the censorship-fixes CSV and the fixes trees.

    The offending file is named rather than described. Both trees are searched, and which
    one a fix landed in is not guessable from the page number - saying only "a fixes tree"
    sends the reader to look for it.

    Args:
        fault: How the two disagree.
        volume: The Fantagraphics volume.
        page_num: The page they disagree about.
        fix_file: The edited image, when there is one.

    Returns:
        The message, ready to print.

    """
    if fault is CensorshipCsvFault.NO_FIX_IMAGE:
        return (
            f"{ERROR_MSG_PREFIX}Censorship fixes CSV records a fix for volume {volume}"
            f' page "{page_num}", but neither fixes tree holds an edited image for it.'
        )

    return (
        f'{ERROR_MSG_PREFIX}Volume {volume} page "{page_num}" has an edited image, but'
        f" the censorship fixes CSV does not record it.\n"
        f'{BLANK_ERR_MSG_PREFIX}Image: "{fix_file}".'
    )


def _fixes_fault_msg(fault: FixesFault, spec: FixesTreeSpec, file: Path, original: Path) -> str:
    """Word one fixes-tree fault.

    Args:
        fault: What is wrong with the file.
        spec: The tree's naming.
        file: The offending file.
        original: The original scan the page would have replaced.

    Returns:
        The message, ready to print.

    """
    exts = " or ".join(spec.allowed_exts)

    if fault is FixesFault.NOTE_WITHOUT_IMAGE:
        return f'{ERROR_MSG_PREFIX}{spec.label} note has no {exts} match: "{file}".'

    if fault is FixesFault.NOT_AN_IMAGE:
        return f'{ERROR_MSG_PREFIX}{spec.label} must be {exts}: "{file}".'

    if fault is FixesFault.IN_BOTH_TREES:
        return (
            f'{ERROR_MSG_PREFIX}{spec.label} "{file}" should not also have a'
            f" matching {spec.conflicting_label} file."
        )

    return (
        f'{ERROR_MSG_PREFIX}{spec.label} "{file}" does not have a matching'
        f' original file: "{original}".'
    )


def _added_fixes_fault_msg(
    added_fault: AddedFixesFault,
    spec: FixesTreeSpec,
    file: Path,
    policy: AddedPagePolicy,
) -> str:
    """Word the reason a page with no original scan is not a valid addition.

    Args:
        added_fault: Why the added page is not valid.
        spec: The tree's naming.
        file: The offending file.
        policy: The volume's added-page policy, for the range in the message.

    Returns:
        The message, ready to print.

    """
    if added_fault is AddedFixesFault.NOT_NUMERIC:
        return f'{ERROR_MSG_PREFIX}Invalid {spec.tree_label} file: "{file}".'

    if added_fault is AddedFixesFault.UNUSED:
        return f'{ERROR_MSG_PREFIX}{spec.label} is not used in any ini files: "{file}".'

    return (
        f"{ERROR_MSG_PREFIX}{spec.label} is outside page num range"
        f" [{policy.num_fanta_pages + 1}..{MAX_EXTRA_FIXES_PAGE_NUM}]"
        f'{policy.collection_range_msg()}: "{file}".'
    )


class HandRestoredPolicy(StrEnum):
    """What a source tree must hold for a hand-restored title's pages.

    The build reads the hand-restored titles out of the fixes tree, so the png pipeline
    trees must hold nothing for them - a file of theirs there is dead weight nothing
    will ever read. The svg tree is the opposite: it holds the hand-restoration work
    itself, so every one of their pages must be present. Everywhere else the pages are
    unremarkable - the panel segments, notably, are consumed for every title,
    hand-restored or not.
    """

    ALLOWED = "allowed"
    BANNED = "banned"
    REQUIRED = "required"


@dataclass(frozen=True, slots=True)
class SourceTreeSpec:
    """One source tree's expected recursive shape.

    Each tree holds one volume directory per Fantagraphics volume and nothing else, and
    each volume holds only numbered page files - under an `images` subdirectory for the
    image trees, directly in the volume directory for the panel segments tree.
    """

    # How the tree is named in a message: "original", "restored", ...
    label: str
    # The extensions a page file may carry, matched as whole suffixes so that the svg
    # tree's compound ".svg.png" is one extension rather than a ".png" with an odd stem.
    page_file_exts: tuple[str, ...]
    # Whether pages live under an `images` subdirectory (all trees but panel segments).
    has_images_subdir: bool = True
    # Non-page files allowed beside `images` - the original downloads shipped a
    # ComicInfo.xml in some volumes, and that read-only tree is kept as delivered.
    extra_volume_files: frozenset[str] = frozenset()
    # What this tree must hold for a hand-restored title's pages.
    hand_restored: HandRestoredPolicy = HandRestoredPolicy.ALLOWED


ORIGINAL_TREE = SourceTreeSpec(
    label="original",
    page_file_exts=(JPG_FILE_EXT,),
    extra_volume_files=frozenset({"ComicInfo.xml"}),
)
UPSCAYLED_TREE = SourceTreeSpec(
    label="upscayled", page_file_exts=(PNG_FILE_EXT,), hand_restored=HandRestoredPolicy.BANNED
)
RESTORED_TREE = SourceTreeSpec(
    label="restored", page_file_exts=(PNG_FILE_EXT,), hand_restored=HandRestoredPolicy.BANNED
)
RESTORED_UPSCAYLED_TREE = SourceTreeSpec(
    label="restored upscayled",
    page_file_exts=(PNG_FILE_EXT,),
    hand_restored=HandRestoredPolicy.BANNED,
)
RESTORED_SVG_TREE = SourceTreeSpec(
    label="restored svg",
    page_file_exts=(SVG_FILE_EXT, SVG_FILE_EXT + PNG_FILE_EXT),
    hand_restored=HandRestoredPolicy.REQUIRED,
)
PANEL_SEGMENTS_TREE = SourceTreeSpec(
    label="panel segments", page_file_exts=(JSON_FILE_EXT,), has_images_subdir=False
)


def get_page_file_num(name: str, allowed_exts: tuple[str, ...]) -> str | None:
    """Return a numbered page file's page num, or None if the name is not one.

    The extension is matched as a suffix rather than via `Path.suffix`, so a compound
    extension like `.svg.png` counts as one extension, and a stray `144.png.corrupt-bak`
    is not mistaken for a page because its stem happens to survive one `.suffix` strip.

    Args:
        name: The filename, with no directory part.
        allowed_exts: The extensions a page in this tree may carry.

    Returns:
        The page num string, or None if the name is not a page number followed by an
        allowed extension.

    """
    for ext in allowed_exts:
        if name.endswith(ext):
            stem = name.removesuffix(ext)
            if stem.isnumeric():
                return stem

    return None


@dataclass(frozen=True, slots=True)
class PageNumberFaults:
    """What is wrong with a volume's original-scan filenames."""

    non_numeric: list[str]
    out_of_order: list[tuple[str, int]]  # (stem, the number expected in that slot)
    actual_count: int


def unexpected_entries(dir_path: Path, allowed: Iterable[Path]) -> list[Path] | None:
    """Return a directory's entries that are not in the allowed set.

    Set-based. The former `in` against a list was O(entries x allowed), and one caller
    passes every zip symlink in the library - some hundreds - once per series directory.

    Sorted, so a long run of unexpected files reads in filename order rather than in
    whatever order the filesystem hands back.

    Args:
        dir_path: The directory to sweep.
        allowed: The paths that belong there.

    Returns:
        The unexpected entries, or None if the directory is missing - which the two
        callers report differently, one as a finding of its own.

    """
    if not dir_path.is_dir():
        return None

    allowed_paths = set(allowed)

    return sorted(entry for entry in dir_path.iterdir() if entry not in allowed_paths)


def has_restored_file_in_chain(
    dependencies: Iterable[SrceDependency], restored_image_dir: Path
) -> bool:
    """Return whether a restorable page's chain includes a file from the restored tree.

    A restorable page is supposed to be built from its restored file, and a missing
    restored file is supposed to be a hard error rather than a fallback to the scan.
    For the synthetic collections it is not: `get_final_srce_story_file` falls back to
    the staged fixes file - the original scan - so a partially-restored collection stays
    buildable. That fallback resolves to a real, present, perfectly up-to-date file, so
    no existence or timestamp check can see it; the only trace is *which tree* the
    page's source came from.

    Args:
        dependencies: The page's dependencies, as the pipeline reports them.
        restored_image_dir: The comic's restored image dir.

    Returns:
        True if some dependency is a file in the restored image dir.

    """
    # `zipfile.Path` is excluded rather than coerced: only the intro inset lives in a
    # zip, it is always independent, and it is never the restored file.
    return any(
        isinstance(dependency.file, Path) and dependency.file.parent == restored_image_dir
        for dependency in dependencies
    )


def get_upscayled_file_in_chain(
    dependencies: Iterable[SrceDependency], upscayled_image_dir: Path
) -> Path | None:
    """Return the plain upscayled-tree file in a restorable page's chain, if it has one.

    Only a file in the plain upscayled tree is an upscaler's output, so only that file can
    be graded against the upscale recipe. The pages without one are left alone by
    construction rather than by a list of exceptions: a hand-edited upscayled fixes file
    lives in the fixes tree and carries no recipe of ours, and an added-fixes page has no
    upscayled stage in its chain at all.

    A page staged from another volume is a symlink in this volume's upscayled tree, so it
    is found here like any other, and its metadata is read through the link off the
    owning volume's page.

    Args:
        dependencies: The page's dependencies, as the pipeline reports them.
        upscayled_image_dir: The comic's upscayled image dir.

    Returns:
        The upscayled file, or None if the chain holds no file from that dir.

    """
    # `zipfile.Path` is excluded rather than coerced, as in `has_restored_file_in_chain`.
    return next(
        (
            dependency.file
            for dependency in dependencies
            if isinstance(dependency.file, Path) and dependency.file.parent == upscayled_image_dir
        ),
        None,
    )


class StaleUpscale(NamedTuple):
    """An upscayled page a build reads that was not made with the current upscale recipe."""

    file: Path
    # Which upscaler made it, from the file's own metadata. Empty if it records none.
    upscaler: str
    # The recipe it was made with. Empty for a page upscayled before recipes were kept.
    recipe_id: str


def get_stale_upscale(upscayled_file: Path, current_recipe_id: str) -> StaleUpscale | None:
    """Grade an upscayled page against the upscale recipe in force now.

    The recipe id is a hash of the backend, its model and settings, and the scale, so one
    comparison answers both "was this made with waifu2x" and "was it made with the
    waifu2x settings in force now". Changing any of them is meant to fail this check
    until every page has been upscayled again - that is the guarantee it gives.

    Args:
        upscayled_file: The upscayled page. Must exist - a missing one is the dependency
            chain's finding, not this one's.
        current_recipe_id: The id of the recipe the upscale would use now.

    Returns:
        None if the page was made with the current recipe, else what it was made with.

    """
    recipe_id = read_png_metadata(upscayled_file).get(UPSCALE_RECIPE_ID_KEY, "")
    if recipe_id == current_recipe_id:
        return None

    return StaleUpscale(upscayled_file, get_upscaler_used(upscayled_file), recipe_id)


@dataclass(frozen=True, slots=True)
class HomeChain:
    """A staged one-pager's restore chain, in the volume the page really belongs to.

    In the collection the page is an ADDED page, so its chain stops at the restored file
    (see `get_restored_srce_dependencies`) and nothing below that is graded there. Nor
    is it graded at home when the page belongs to no title, because the per-volume walk
    goes title by title. Vol 20 page 036 sat on a pre-recipe Upscayl upscale for a year
    that way, unreported by either.

    Built from the home volume's real files rather than the collection's links: a link's
    timestamp is its own, so restaging moves it without anything having been rebuilt,
    and the restored-upscayled stage is not staged at all.
    """

    # The head of the chain: the home volume's restored page.
    restored_file: Path
    # Restored-upscayled, restored svg, upscayled, original - newest stage first.
    dependencies: list[SrceDependency]
    # The plain-tree upscayled page, the only one carrying a recipe of ours. None when a
    # hand-edited upscayled fix stands in for it.
    upscayled_file: Path | None
    is_hand_restored: bool


def get_home_chain(comics_database: ComicsDatabase, volume: int, page: str) -> HomeChain:
    """Return a page's restore chain in its own volume.

    The scan and the upscayl are taken with the fixes trees' precedence, through the same
    `collection_sources` functions the stager uses, so the chain graded is the one the
    restore read.

    Args:
        comics_database: The database supplying the volume directory paths.
        volume: The Fantagraphics volume the page belongs to.
        page: The page number in that volume, zero-padded (see `get_page_str`).

    Returns:
        The chain. A stage not on disk has the -1 timestamp, as in
        `get_restored_srce_dependencies`.

    """
    upscayled_file = upscayled_scan_source(comics_database, volume, page)
    plain_upscayled_dir = comics_database.get_fantagraphics_upscayled_volume_image_dir(volume)

    return HomeChain(
        restored_file=comics_database.get_fantagraphics_restored_volume_image_dir(volume)
        / (page + PNG_FILE_EXT),
        dependencies=get_restore_stage_dependencies(
            comics_database.get_fantagraphics_restored_upscayled_volume_image_dir(volume)
            / (page + PNG_FILE_EXT),
            comics_database.get_fantagraphics_restored_svg_volume_image_dir(volume)
            / (page + SVG_FILE_EXT),
            upscayled_file,
            original_scan_source(comics_database, volume, page),
        ),
        upscayled_file=upscayled_file if upscayled_file.parent == plain_upscayled_dir else None,
        is_hand_restored=(volume, page) in HAND_RESTORED_PAGES,
    )


def check_panel_segments_file(
    segments_file: Path,
    *,
    has_overall_bounds_override: bool,
    panel_order_file: Path | None,
    restored_image: Path | None,
) -> tuple[str, ...]:
    """Return every fault in a panel segments json, as messages.

    A missing file is not a fault here - the dependency chain reports that. The panel
    order is the public panel numbering, so the file must hold the panels in our reading
    order (plus any `NNN-panel-order.json` override), not kumiko's.

    Args:
        segments_file: The panel segments json.
        has_overall_bounds_override: A `NNN-overall-bounds-only.jpg` fix exists.
        panel_order_file: The page's `NNN-panel-order.json` fix, if any.
        restored_image: When given, the json's page size must match this image's.

    Returns:
        The fault messages, empty when the file is good.

    """
    if not segments_file.is_file():
        return ()

    try:
        with segments_file.open() as f:
            segment_info = json.load(f)
    except (OSError, ValueError) as e:
        # `ValueError` covers both a json that will not parse and bytes that are not
        # text at all - a flipped bit can produce either.
        return (f"Not valid JSON: {e}.",)
    if not isinstance(segment_info, dict):
        return ("The top-level JSON value is not an object.",)

    panel_order = None
    if panel_order_file is not None:
        try:
            panel_order = read_panel_order_override(panel_order_file)
        except ValueError as e:  # includes json.JSONDecodeError
            return (f'Bad panel order override "{get_relpath(panel_order_file)}": {e}',)

    actual_page_size = None
    if restored_image is not None:
        try:
            actual_page_size = get_image_size(restored_image)
        except (OSError, ValueError) as e:
            return (f'Cannot read the restored image "{get_relpath(restored_image)}": {e}',)

    findings = validate_panel_segments(
        segment_info,
        has_overall_bounds_override=has_overall_bounds_override,
        panel_order_override=panel_order,
        actual_page_size=actual_page_size,
    )
    return tuple(get_panel_segments_finding_msg(finding) for finding in findings)


def panel_segments_are_stale(segments_file: Path, override_file: Path | None) -> bool:
    """Return whether a panel segments json predates an override it was computed from.

    The override is the page's hand-drawn bounds image or its outlines: a page has one or
    the other, and its panels come from whichever it has.

    Kept out of the restore chain deliberately. The chain is linear - each stage compared
    against the one before it - but the panel segments are computed from *two* things: the
    restored page and this hand-made override. Putting the override in the chain makes
    the restored page compare against the override instead of against the segments, which
    silently masks an inverted-segments fault whenever the override is the newest of the
    three. So the fork is graded here instead.

    Args:
        segments_file: The panel segments json.
        override_file: The bounds override or the outlines override, or None if the page
            has none.

    Returns:
        True if the segments predate the override.

    """
    if override_file is None or not override_file.is_file():
        return False

    # A segments file that is not there at all is already the chain's missing-stage
    # finding; saying it a second way would only pad the report.
    if not segments_file.is_file():
        return False

    # A staged one-pager's segments are a link, and it is the file they are in that has to
    # be newer than the override: the link keeps the time it was staged at.
    return segments_file.stat().st_mtime < override_file.stat().st_mtime


def get_newer_panel_overrides(comic: ComicBook, page_num: int, segments_file: Path) -> list[Path]:
    """Return the overrides a page's panel segments were computed from and now predate.

    Args:
        comic: The comic the page is in.
        page_num: The page's number in its volume.
        segments_file: The page's panel segments json.

    Returns:
        The page's bounds override, its outlines override, or neither. A page has only
        one of them, so never both.

    """
    overrides = (
        comic.get_final_fixes_panel_bounds_file(page_num),
        comic.get_final_fixes_panel_outlines_file(page_num),
    )

    return [
        override_file
        for override_file in overrides
        if override_file is not None and panel_segments_are_stale(segments_file, override_file)
    ]


def _link_target(link: Path) -> Path | None:
    """Return where `link` points, or None if it is not a symlink.

    `Path.resolve` is not what is wanted and is actively wrong here: it resolves *every*
    component, and the `Fantagraphics-*` library directories are themselves symlinks onto
    another drive. A resolved page therefore lands outside `BARKS_ROOT_DIR`, where
    `get_relpath` falls back to the last two components - so the volume, which is the
    whole point of naming the path, is the part that gets cut, leaving "images/095.png".

    Args:
        link: The path to follow one step.

    Returns:
        The target, made absolute against the link's own directory if it is relative, or
        None when `link` is not a symlink.

    """
    if not link.is_symlink():
        return None

    target = link.readlink()

    return target if target.is_absolute() else link.parent / target


def staged_page_source(segments_file: Path, restored_file: Path) -> Path | None:
    """Return where a page staged from another volume really lives, or None if it is home.

    A synthetic collection's pages are symlinks into the volumes the pages belong to, so
    a finding against one names a path in the collection - `All One-Pagers` page 593 -
    when the file to fix is page 095 of volume 20. Worse, the collection is the *only*
    place these are checked at all: the per-volume walk goes title by title, and a
    one-pager has no `.ini` of its own, so volume 20's own run never reaches page 095.
    The finding is therefore both real and the only one there will be, and it has to say
    where the work is.

    Either side being a symlink is enough, which is the same rule
    `barks-batch-panel-bounds` refuses on, and the two must agree or the report sends you
    somewhere that tool will not act. The segments file alone is not enough: a page whose
    home volume had not been bounded yet had nothing to link, so the segments were written
    into the collection as a real file while the scan above them stayed a link - `The Big
    Bobber` is in exactly that state. Those segments were computed against the
    collection's own `bounded/` directory, keyed by the collection page number, so the
    home volume's override was never seen. (Overrides are found by the one-pager's own
    volume and page now, but where the segments are made still has to be said.)

    Args:
        segments_file: The page's panel segments json, as the collection names it.
        restored_file: The restored scan those segments were computed from.

    Returns:
        The page's real path, naming the volume and page to fix, or None when the page
        belongs to the volume being checked.

    """
    # The scan first: it is the page itself, it is a link whenever the page is staged at
    # all, and the fix is a re-run of `barks-batch-panel-bounds` over it rather than an
    # edit to the json.
    return _link_target(restored_file) or _link_target(segments_file)


def _has_staged_original_scan(links: list[tuple[Path, Path]]) -> bool:
    """Return whether a member's original scan is staged, in either extension.

    Without the original scan the collection has no image for the member at all. Which
    of the *other* artifacts are required is decided by `unstaged_artifacts`.

    `original_scan_slot` names the slot; this only asks whether it is filled. It used to
    pick the slot out by a ``.jpg`` suffix, which reported every png-fixed member as
    unstaged - see there.
    """
    slot = original_scan_slot(links)

    return slot is not None and slot.exists()


def unstaged_artifacts(links: list[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """Return the candidates whose source exists upstream but which were never staged.

    An artifact with no source is not a fault: the collections are staged before the
    pipeline runs, so a member that has not been restored yet legitimately has no
    restored file to link to. An artifact that *does* exist upstream and has no link is
    a fault - the build will not see it, and nothing else here can tell, because every
    other check grades the links that exist rather than the ones that should.

    Deriving the requirement from the stager's own candidate list is what keeps this
    honest: the one-pagers' six artifacts and the covers' two come from
    `_one_pager_candidate_links` and `_cover_candidate_links`, so a change to either
    stager cannot leave this check behind.

    Args:
        links: One member's `(link, source)` candidates.

    Returns:
        The candidates that should have been staged and were not.

    """
    # A dangling symlink is excluded - that is a separate, better-named finding.
    return [
        (link, source)
        for link, source in links
        if source.is_file() and not link.exists() and not link.is_symlink()
    ]


@dataclass(frozen=True, slots=True)
class MisplacedFile:
    """A real file in a collection slot that is not a picture of the slot's member.

    Attributes:
        title: The member the slot is staged for.
        path: The real file.
        detail: How it was judged - its correlation with the member's own scan, or why it
            could not be compared at all.
        owner: The member whose scan it does match, or None if it matches none.
        owner_scan_slot: That member's scan slot, whose stem is the page it belongs on.

    """

    title: Titles
    path: Path
    detail: str
    owner: Titles | None = None
    owner_scan_slot: Path | None = None


def _content_checked_files(links: list[tuple[Path, Path]]) -> list[Path]:
    """Return a member's real upscayled and restored files - the ones held to its scan.

    Only real files: a link's picture is its target's, and where a link points is graded
    on its own. Which slots those are is `derived_image_slots`' to say; the ``.svg.png``
    it leaves out is line art, which matches its scan too loosely to judge by.

    Args:
        links: One member's `(link, source)` candidates.

    Returns:
        The member's real image files other than its scan, in candidate order.

    """
    return [link for link in derived_image_slots(links) if link.exists() and not link.is_symlink()]


def _scan_thumbnails(
    links_by_title: dict[Titles, list[tuple[Path, Path]]],
) -> dict[Titles, tuple[Path, Image.Image]]:
    """Return every member's scan slot and its check thumbnail, skipping unreadable scans."""
    thumbnails: dict[Titles, tuple[Path, Image.Image]] = {}
    for title, links in links_by_title.items():
        scan_slot = original_scan_slot(links)
        if scan_slot is None or not scan_slot.exists():
            continue
        try:
            thumbnails[title] = (scan_slot, get_check_thumbnail(scan_slot))
        except (OSError, SyntaxError):
            continue

    return thumbnails


def _matching_member(
    thumbnail: Image.Image, scan_thumbnails: dict[Titles, tuple[Path, Image.Image]]
) -> Titles | None:
    """Return the member whose scan a thumbnail matches best, or None if it matches none."""
    best: Titles | None = None
    best_correlation = MIN_SCAN_CORRELATION
    for title, (_scan_slot, scan_thumbnail) in scan_thumbnails.items():
        correlation = get_thumbnail_correlation(thumbnail, scan_thumbnail)
        if correlation >= best_correlation:
            best, best_correlation = title, correlation

    return best


def _files_to_compare(
    links_by_title: dict[Titles, list[tuple[Path, Path]]],
) -> list[tuple[Titles, Path, list[Path]]]:
    """Return each member with real files to hold to its scan: `(member, scan, files)`."""
    to_compare: list[tuple[Titles, Path, list[Path]]] = []
    for title, links in links_by_title.items():
        scan_slot = original_scan_slot(links)
        files = _content_checked_files(links)
        # A missing scan is reported as itself, and there is nothing to compare against.
        if scan_slot is None or not scan_slot.exists() or not files:
            continue
        to_compare.append((title, scan_slot, files))

    return to_compare


def _logged_misplaced_files(
    collection_str: str, links_by_title: dict[Titles, list[tuple[Path, Path]]]
) -> list[MisplacedFile]:
    """Run `find_misplaced_files`, saying at SUCCESS level what it is doing and for how long.

    It is the slow part of the whole precondition stage - over a minute for "All
    One-Pagers" - and was otherwise a silent gap after "Checking preconditions".
    """
    num_files = sum(len(files) for _title, _scan, files in _files_to_compare(links_by_title))
    if not num_files:
        return []

    logger.success(
        f'Comparing the {num_files} real files staged in "{collection_str}" with their scans.'
    )
    start = time.perf_counter()
    misplaced = find_misplaced_files(links_by_title)
    logger.success(
        f'Compared the real files in "{collection_str}" in {time.perf_counter() - start:.0f}s.'
    )

    return misplaced


# How many real files `find_misplaced_files` compares between progress lines: about
# ten seconds' worth.
_CONTENT_PROGRESS_EVERY = 10


def find_misplaced_files(
    links_by_title: dict[Titles, list[tuple[Path, Path]]],
) -> list[MisplacedFile]:
    """Return the real files in a collection's slots that are pictures of some other member.

    Member *i* is page ``base + i``, so locating, adding or reordering a member renumbers
    every later page. Links are restaged at their new numbers; a real file - the pipeline's
    own output for a member whose home volume never built it - stays under the number it
    was written at, which is now another member's page. Nothing else here can see that: the
    file is a valid page with consistent timestamps, it has no source to compare with, and
    its metadata names the slot, not the member. Slots 616-627 of "All One-Pagers" held
    July's upscales and restores of twelve other gags until October, built into the cbz.

    So each real file is compared with the scan staged for its own member, which is a link
    and so is restaged with the numbering. On a mismatch every member's scan is tried, to
    name the page the file belongs on.

    Args:
        links_by_title: Each member's `(link, source)` candidates.

    Returns:
        One entry per real file that does not match its member's scan, in member order.

    """
    misplaced: list[MisplacedFile] = []
    all_scans: dict[Titles, tuple[Path, Image.Image]] | None = None

    # Worked out up front so the progress lines can give a total: decoding the upscales
    # takes over a second a file, and a whole-library run has dozens of them.
    to_compare = _files_to_compare(links_by_title)
    total = sum(len(files) for _title, _scan_slot, files in to_compare)
    num_compared = 0

    for title, scan_slot, files in to_compare:
        try:
            scan_thumbnail = get_check_thumbnail(scan_slot)
        except (OSError, SyntaxError) as e:
            detail = f"could not be compared with its scan, which is unreadable ({e})"
            misplaced.extend(MisplacedFile(title, path, detail) for path in files)
            continue

        for path in files:
            # Counted before this file is compared, so the line reports files finished.
            if num_compared and num_compared % _CONTENT_PROGRESS_EVERY == 0:
                logger.success(f"  Compared {num_compared} of {total} files.")
            num_compared += 1
            try:
                thumbnail = get_check_thumbnail(path)
            except (OSError, SyntaxError) as e:
                detail = f"could not be compared with its scan ({e})"
                misplaced.append(MisplacedFile(title, path, detail))
                continue

            correlation = get_thumbnail_correlation(thumbnail, scan_thumbnail)

            if correlation >= MIN_SCAN_CORRELATION:
                continue

            if all_scans is None:
                all_scans = _scan_thumbnails(links_by_title)
            owner = _matching_member(thumbnail, all_scans)
            detail = f"correlates {correlation:.2f} with its own scan"
            if owner is None:
                misplaced.append(MisplacedFile(title, path, detail))
            else:
                misplaced.append(MisplacedFile(title, path, detail, owner, all_scans[owner][0]))

    return misplaced


def check_collection_staged_links(
    collection: Titles,
    links_by_title: dict[Titles, list[tuple[Path, Path]]],
    *,
    check_content: bool = True,
) -> int:
    """Check one collection's staged links against the sources they were made from.

    Module level, and takes the link map rather than a database: it consults no checker
    state, so requiring a `ComicsIntegrityChecker` to reach it only ever meant a test had
    to invent a database it would never touch.

    Args:
        collection: The collection title, for the error messages.
        links_by_title: Each member's `(link, source)` candidates.
        check_content: Also hold each real file to its member's scan - see
            `find_misplaced_files`. It decodes every real upscale, so it is the slow part.

    Returns:
        0 if the collection's staging is consistent, 1 otherwise.

    """
    collection_str = ENUM_TO_STR_TITLE[collection]
    restage_msg = f'Restage "{collection_str}"'
    ret_code = 0

    for title, links in links_by_title.items():
        title_str = ENUM_TO_STR_TITLE[title]

        for link, source in links:
            if link.is_symlink() and not link.exists():
                print(
                    f"{ERROR_MSG_PREFIX}Staged link for"
                    f' "{title_str}" is dangling: "{get_relpath(link)}"'
                    f' -> "{link.readlink()}".\n'
                    f"{BLANK_ERR_MSG_PREFIX}{restage_msg}.",
                )
                ret_code = 1
            elif link.is_symlink() and link.resolve() != source.resolve():
                # The page's own files are fine; it is the mapping that is wrong.
                print(
                    f"{ERROR_MSG_PREFIX}Staged link for"
                    f' "{title_str}" points at the wrong source:'
                    f' "{get_relpath(link)}"\n'
                    f'{BLANK_ERR_MSG_PREFIX}points at "{link.readlink()}"\n'
                    f'{BLANK_ERR_MSG_PREFIX}expected  "{get_relpath(source)}"\n'
                    f"{BLANK_ERR_MSG_PREFIX}Either the location table has changed"
                    f" without a restage, so members may be under each other's pages,"
                    f" or the page has gained a fix that supersedes what is staged."
                    f" {restage_msg}.",
                )
                ret_code = 1
            elif (
                link.exists()
                and not link.is_symlink()
                and source.is_file()
                and not is_staged_copy(link, source)
            ):
                # A real file with no upstream source is normal - the pipeline fills a
                # missing stage in place - and so is one that still holds exactly what
                # its source holds, which is what `barks-stage-covers --copy` leaves.
                # One that differs from an upstream source has diverged from it and will
                # not pick up a re-restore. A plain restage will not replace it either:
                # the stager never links over a real file.
                print(
                    f"{ERROR_MSG_PREFIX}Staged file for"
                    f' "{title_str}" is a real file that differs from its source:'
                    f' "{get_relpath(link)}".\n'
                    f"{BLANK_ERR_MSG_PREFIX}It will not track"
                    f' "{get_relpath(source)}". If it is an out-of-date copy, restage'
                    f' "{collection_str}" with --copy; otherwise move it aside and restage.',
                )
                ret_code = 1

        if not _has_staged_original_scan(links):
            print(
                f'{ERROR_MSG_PREFIX}"{title_str}" is located but has no staged'
                f' original scan, so "{collection_str}" has no page for it.\n'
                f"{BLANK_ERR_MSG_PREFIX}{restage_msg}.",
            )
            ret_code = 1

        for link, source in unstaged_artifacts(links):
            print(
                f"{ERROR_MSG_PREFIX}Staged artifact for"
                f' "{title_str}" is missing: "{get_relpath(link)}".\n'
                f'{BLANK_ERR_MSG_PREFIX}Its source "{get_relpath(source)}" exists, so the'
                f" build will not see it. {restage_msg}.",
            )
            ret_code = 1

    misplaced = _logged_misplaced_files(collection_str, links_by_title) if check_content else []
    for found in misplaced:
        if found.owner is None or found.owner_scan_slot is None:
            belongs = "and matches no member's scan. Rebuild it from the scan staged beside it."
        else:
            belongs = (
                f'and is "{ENUM_TO_STR_TITLE[found.owner]}" - page'
                f" {found.owner_scan_slot.stem}. A real file keeps the page number it was"
                f" written at when the collection is renumbered; move it to that page's slot."
            )
        print(
            f"{ERROR_MSG_PREFIX}Real file for"
            f' "{ENUM_TO_STR_TITLE[found.title]}" is not its page: "{get_relpath(found.path)}".\n'
            f"{BLANK_ERR_MSG_PREFIX}It {found.detail}, {belongs}",
        )
        ret_code = 1

    return ret_code


def check_contiguous_page_numbers(stems: Sequence[str]) -> PageNumberFaults:
    """Verify a volume's original scans are numbered 1..n with no gaps.

    Takes stems rather than paths, so it needs no filesystem, and reports every fault
    rather than the first: one gap misnumbers every later page, and seeing the whole run
    is what says whether a file is missing or the numbering restarts.

    A non-numeric stem is collected, not raised. `int(file.stem)` used to be unguarded,
    so one stray "notes.txt" aborted the check for all thirty volumes with a ValueError
    out of a function whose contract is to return 0 or 1. It also counted toward the
    expected page number, shifting every page after it.

    Args:
        stems: The filename stems, in directory order.

    Returns:
        Every fault found, and the number of pages actually seen.

    """
    non_numeric: list[str] = []
    out_of_order: list[tuple[str, int]] = []
    expected_page_num = 0

    for stem in stems:
        if not stem.isnumeric():
            non_numeric.append(stem)
            continue

        expected_page_num += 1
        if int(stem) != expected_page_num:
            out_of_order.append((stem, expected_page_num))

    return PageNumberFaults(non_numeric, out_of_order, expected_page_num)


# The leading "NNN " of a dest dir name, as `get_dest_comic_dirname` writes it.
_DEST_DIRNAME_NUM_RE = re.compile(r"^(\d+) ")
_SUMMARY_CHRONO_NUM_RE = re.compile(r"^chronological number\s*=\s*(\d+)\s*$", re.MULTILINE)


def _dirname_number(dirname: str) -> int | None:
    match = _DEST_DIRNAME_NUM_RE.match(dirname)
    return int(match.group(1)) if match else None


def _json_field(file: Path, key: str) -> str | None:
    try:
        value = json.loads(file.read_text()).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def recorded_chronological_numbers(dest_dir: Path) -> dict[Path, int]:
    """Read the chronological number each of a built comic's info files recorded.

    Three files carry it: the summary's own "chronological number" line, the metadata's
    `dest_dir` path and the srce-dest map's `dest_dirname`. A file that is absent, cannot
    be read, or does not hold the number is left out - a missing info file is already
    its own finding, and this check has nothing to compare for it.

    Args:
        dest_dir: The built comic's directory.

    Returns:
        Each info file that recorded a number, with that number.

    """
    recorded: dict[Path, int] = {}

    summary_file = dest_dir / SUMMARY_FILENAME
    try:
        match = _SUMMARY_CHRONO_NUM_RE.search(summary_file.read_text())
    except OSError:
        match = None
    if match:
        recorded[summary_file] = int(match.group(1))

    # The metadata holds the whole dest dir path; the srce-dest map holds just its name.
    metadata_file = dest_dir / JSON_METADATA_FILENAME
    recorded_dest_dir = _json_field(metadata_file, "dest_dir")
    srce_map_file = dest_dir / DEST_SRCE_MAP_FILENAME
    for file, dirname in (
        (metadata_file, None if recorded_dest_dir is None else Path(recorded_dest_dir).name),
        (srce_map_file, _json_field(srce_map_file, "dest_dirname")),
    ):
        num = None if dirname is None else _dirname_number(dirname)
        if num is not None:
            recorded[file] = num

    return recorded


def stale_chronological_numbers(dest_dir: Path, expected: int) -> list[tuple[Path, int]]:
    """Return the info files whose recorded chronological number is not `expected`.

    This is what the artifact rename fix leaves behind, by design: it renames a built
    comic's dir, zip and symlinks onto a new chronological number but never rewrites
    file contents, so the info files keep the number the comic was built under. Nothing
    reads the number back out of them, so the mismatch is cosmetic until the next
    rebuild - but it is reported, so a renamed-not-rebuilt comic is visible.

    Args:
        dest_dir: The built comic's directory.
        expected: The comic's current chronological number.

    Returns:
        `(info file, recorded number)` for each file that disagrees, in a fixed order.

    """
    return sorted(
        (file, num)
        for file, num in recorded_chronological_numbers(dest_dir).items()
        if num != expected
    )


@dataclass
class HashErrors:
    """What is wrong with a comic's record of the ini it was built from.

    At most one fault is set: no metadata file (never built), a metadata file that
    cannot be read, one with no ini hash recorded, or a recorded hash that differs
    from the ini file's own.
    """

    metadata_file: Path | None = None
    metadata_unreadable: tuple[Path, str] | None = None
    metadata_missing_hash: Path | None = None
    expected_hash: str = ""
    file_to_hash: Path | None = None
    file_hash: str = ""


@dataclass
class OutOfDateErrors:
    """Everything found wrong with one title's built files, gathered for one report."""

    title: str
    dest_dir_files_missing: list[Path] = field(default_factory=list)
    dest_dir_files_out_of_date: list[Path] = field(default_factory=list)
    srce_and_dest_files_missing: list[tuple[Path, Path]] = field(default_factory=list)
    srce_and_dest_files_out_of_date: list[tuple[Path, Path]] = field(default_factory=list)
    pages_built_without_restored_file: list[tuple[Path, Path]] = field(default_factory=list)
    # `(bounds or outlines override, segments json)` - the segments were computed before
    # the hand-made override they should have been computed from.
    stale_panel_segments: list[tuple[Path, Path]] = field(default_factory=list)
    # `(segments json, fault messages, staged source)` - the segments file's content is
    # wrong: panels out of reading order, overlapping, outside the page, or bounds that do
    # not add up. The third is the page's real path when it is staged into a synthetic
    # collection from another volume (see `staged_page_source`), and None when it is home.
    invalid_panel_segments: list[tuple[Path, tuple[str, ...], Path | None]] = field(
        default_factory=list
    )
    # Upscayled pages the build reads that were not made with the current upscale recipe.
    stale_upscayled_files: list[StaleUpscale] = field(default_factory=list)
    unexpected_dest_image_files: list[Path] = field(default_factory=list)
    exception_errors: list[str] = field(default_factory=list)
    zip_errors: ZipOutOfDateErrors = field(default_factory=ZipOutOfDateErrors)
    series_zip_symlink_errors: ZipSymlinkOutOfDateErrors = field(
        default_factory=ZipSymlinkOutOfDateErrors
    )
    year_zip_symlink_errors: ZipSymlinkOutOfDateErrors = field(
        default_factory=ZipSymlinkOutOfDateErrors
    )
    max_srce: MaxTimestamp | None = None
    max_dest: MaxTimestamp | None = None
    # What `stale_upscayled_files` was graded against, for the report.
    current_upscale_recipe: str = ""
    # Set when a title's page list could not be built, so the per-page and dest-dir checks
    # never ran. Reported, because otherwise the one exception that stopped them reads as
    # the whole of what is wrong with the title.
    checks_skipped: bool = False
    # `(info file, recorded number)` - info files that recorded a chronological number
    # other than the comic's current one, as `stale_chronological_numbers` finds them.
    # A warning only, so it is deliberately not part of `is_error`: the comic was
    # renamed onto its new number without a rebuild, and nothing reads the old one.
    stale_chronological_numbers: list[tuple[Path, int]] = field(default_factory=list)
    expected_chronological_number: int = 0

    @property
    def file_findings(self) -> bool:
        """Whether any per-file finding was recorded - missing, stale, or an exception."""
        return bool(
            self.srce_and_dest_files_missing
            or self.srce_and_dest_files_out_of_date
            or self.pages_built_without_restored_file
            or self.stale_panel_segments
            or self.invalid_panel_segments
            or self.stale_upscayled_files
            or self.dest_dir_files_missing
            or self.dest_dir_files_out_of_date
            or self.exception_errors
        )

    @property
    def zip_findings(self) -> bool:
        """Whether the zip or either of its symlinks is missing or out of date."""
        zip_flags = (
            self.zip_errors.missing,
            self.zip_errors.out_of_date_wrt_srce,
            self.zip_errors.out_of_date_wrt_dest,
        )
        symlink_flags = (
            (symlink.missing, symlink.out_of_date_wrt_zip, symlink.out_of_date_wrt_dest)
            for symlink in (self.series_zip_symlink_errors, self.year_zip_symlink_errors)
        )

        return any(zip_flags) or any(any(flags) for flags in symlink_flags)

    @property
    def is_error(self) -> bool:
        """Whether this title has anything to report - the exit code, and nothing else.

        Derived, so that every field the report can print is reachable from here by
        construction. This used to be a separately-maintained assignment, and it had
        drifted: it omitted `dest_dir_files_out_of_date` and both symlinks'
        out-of-date-versus-dest flags, so those three findings printed as errors and the
        run still exited 0. Nothing enforced the correspondence, because there was
        nothing to enforce it against - a stored field can always be one term short.
        """
        return self.file_findings or self.zip_findings or bool(self.unexpected_dest_image_files)


def check_home_chain(
    home_chain: HomeChain, errors: OutOfDateErrors, current_upscale_recipe_id: str
) -> None:
    """Grade a staged page's chain in its home volume, as its own title's run would.

    The same two checks as a title page gets: the stages' timestamps must decrease down
    the chain, and the upscayled page must be at the current recipe. The home restored
    page heads the chain in place of the collection's dest page, which is graded
    separately against the collection's own link.

    Args:
        home_chain: The page's chain in its home volume.
        errors: Where the findings go.
        current_upscale_recipe_id: The recipe a re-run of the upscale would use, or empty
            to skip the recipe check.

    """
    # A dangling staged link is `check_staged_collection_links`' finding.
    if not home_chain.restored_file.is_file():
        return

    chain = walk_srce_dependency_chain(
        home_chain.dependencies,
        home_chain.restored_file,
        get_timestamp(home_chain.restored_file),
        None,
        is_a_comic=True,
    )
    errors.srce_and_dest_files_out_of_date.extend(chain.stale_pairs)

    if (
        current_upscale_recipe_id
        and home_chain.upscayled_file is not None
        and home_chain.upscayled_file.is_file()
        and not home_chain.is_hand_restored
    ):
        stale = get_stale_upscale(home_chain.upscayled_file, current_upscale_recipe_id)
        if stale is not None:
            errors.stale_upscayled_files.append(stale)


class ComicsIntegrityChecker:
    """Checks the library's source trees and each title's built comic against them.

    A finding is printed to stdout as it is found and counted in the exit code; a run
    never stops at the first one.
    """

    def __init__(  # noqa: PLR0913
        self,
        comics_db: ComicsDatabase,
        no_check_for_unexpected_files: bool,
        no_check_symlinks: bool,
        no_check_censorship_csv: bool = False,
        *,
        check_panel_segment_image_size: bool = False,
        check_slot_content: bool = True,
    ) -> None:
        self.comics_database = comics_db

        self._check_for_unexpected_files = not no_check_for_unexpected_files
        self._check_symlinks = not no_check_symlinks
        self.check_censorship_fixes = not no_check_censorship_csv
        # Opens every restorable page image, so it is opt-in.
        self._check_panel_segment_image_size = check_panel_segment_image_size
        # Decodes every real file in the collections' slots, the upscales at 8700x12000,
        # so a run can leave it out. It is left out anyway when no collection is in scope.
        self._check_slot_content = check_slot_content
        # The recipe a re-run of the upscale would use, so that a page passes only if
        # upscaling it again would change nothing.
        self._current_upscale_recipe = get_current_recipe(DEFAULT_UPSCALER, UPSCALE_SCALE)
        # Titles whose `ComicBook` would not load. Several checks load every title, so
        # this is what keeps one bad ini to one finding - and what fails the run for a
        # bad title that the run's own title list never reached.
        self._failed_load_titles: set[str] = set()

    def _load_comic(self, title: str) -> ComicBook | None:
        """Load one title's comic, reporting a title that will not load as a finding.

        Every check that walks the titles goes through here. A malformed ini used to
        raise straight out of whichever check met it first and end the run, so the one
        tool meant to report a damaged file was stopped by it.

        Args:
            title: The story title.

        Returns:
            The comic, or None if it could not be loaded; the reason is printed the first
            time that title fails.

        """
        try:
            return self.comics_database.get_comic_book(title)
        except COMIC_LOAD_ERRORS as e:
            if title not in self._failed_load_titles:
                self._failed_load_titles.add(title)
                print(
                    f'\n{ERROR_MSG_PREFIX}Could not load "{title}", so nothing about it'
                    f" was checked.\n"
                    f"{BLANK_ERR_MSG_PREFIX}{error_summary(e)}",
                )
            return None

    def check_comics_integrity(
        self, titles: list[str], *, fix_names: bool = False, apply_fixes: bool = False
    ) -> int:
        """Run the whole check, or the artifact rename fix in its place.

        Args:
            titles: The story titles to check; empty means every story title.
            fix_names: Plan the artifact renames instead of checking the titles.
            apply_fixes: With `fix_names`, carry the renames out.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        with quiet_panel_bbox_height_warnings():
            return self._check_comics_integrity(
                titles, fix_names=fix_names, apply_fixes=apply_fixes
            )

    def _check_comics_integrity(
        self, titles: list[str], *, fix_names: bool, apply_fixes: bool
    ) -> int:
        print()

        # Logged at SUCCESS, like the per-volume lines, so that a run at that level is
        # not silent through the preconditions - the staged-links check alone takes
        # most of a minute.
        logger.success("Checking preconditions.")
        if self._check_preconditions(titles) != 0:
            return 1

        titles_to_check = titles or self.comics_database.get_all_story_titles()
        num_volumes = len({self.comics_database.get_fanta_volume_int(t) for t in titles_to_check})
        logger.success(
            f"Preconditions passed: checking {len(titles_to_check)} title(s)"
            f" in {num_volumes} volume(s)."
        )

        # A third tier, between the other two: the gates validate the build's *inputs*,
        # this repairs its *outputs*, and the report below then describes whatever
        # remains. Its findings stay out of `OutOfDateErrors` because it is a whole-tree
        # operation with no per-title home.
        # Non-zero also covers a dry run that found work to do: it deliberately changed
        # nothing, so there is no point reporting on a tree it has just said is stale. A
        # dry run that found nothing carries on, like an apply.
        if fix_names and run_artifact_rename_fix(self.comics_database, apply=apply_fixes) != 0:
            return 1

        unexpected_files = self.check_no_unexpected_files() != 0

        # Not a precondition: a misfiled override spoils the one page, and stopping the
        # whole check for it would hide everything else there is to say.
        bad_overrides = self.check_panel_overrides(titles) != 0

        ret_code = self.check_titles_by_volume(titles_to_check)

        if self._failed_load_titles or bad_overrides:
            ret_code = 1

        if ret_code == 0:
            if unexpected_files:
                logger.warning("There were unexpected files but no other problems found.")
                ret_code = 1
            else:
                scope = f"{len(titles)} title(s)" if titles else "every title"
                logger.success(f"Integrity check passed: no problems found in {scope}.")

        return ret_code

    def _check_preconditions(self, titles: list[str]) -> int:
        """Run the gate checks that must pass before any per-title check is meaningful.

        These validate the *inputs* to the build - the read-only original tree, the
        directory structure, the fixes-and-additions files, and the ini/series-info
        agreement. A failure here aborts the run and is printed immediately rather
        than collected, because per-title results computed against a malformed source
        tree are noise: one broken input would produce a wall of downstream errors
        that all disappear once the input is fixed.

        Per-title findings are the other tier - they accumulate into `OutOfDateErrors`
        and are reported together at the end.

        Args:
            titles: The titles this run checks; empty for every title.

        Returns:
            0 if every precondition holds, 1 otherwise.

        """
        if self.check_comics_source_is_readonly() != 0:
            return 1

        if self.check_directory_structure() != 0:
            return 1

        if self.check_ini_files_match_series_info() != 0:
            return 1

        if self.check_staged_collection_links(titles) != 0:
            return 1

        if self.check_fantagraphics_files() != 0:
            return 1

        return 0

    @staticmethod
    def make_out_of_date_errors(title: str) -> OutOfDateErrors:
        """Return one title's findings, with nothing found yet."""
        return OutOfDateErrors(title=title)

    def check_comics_source_is_readonly(self) -> int:
        """Check the Fantagraphics original tree cannot be written to.

        Returns:
            0 if it is all read-only, 1 otherwise.

        """
        logger.info("Checking Fantagraphics original directories are readonly.")

        ret_code = self.check_folder_and_contents_are_readonly(
            self.comics_database.get_fantagraphics_original_root_dir(),
        )

        if ret_code == 0:
            logger.info("All Fantagraphics original directories are readonly.")
        else:
            logger.error("There are Fantagraphics original directories that are not readonly.")

        return ret_code

    def check_fantagraphics_files(self) -> int:
        """Check the original scans and the fixes trees of every volume.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        logger.info("Checking Fantagraphics files.")

        ret_code = self.check_all_fantagraphics_original_dirs()
        ret = self.check_all_fixes_and_additions_files()
        if ret != 0:
            ret_code = ret
        if self.check_censorship_fixes:
            ret = self.check_censorship_fixes_csv()
            if ret != 0:
                ret_code = ret

        if ret_code == 0:
            logger.info("All Fantagraphics files are OK.")
        else:
            logger.error("There were issues with some Fantagraphics files.")

        return ret_code

    def check_all_fantagraphics_original_dirs(self) -> int:
        """Check every volume's original scans.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        ret_code = 0

        for volume in range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1):
            if self.check_fantagraphics_original_dirs(volume) != 0:
                ret_code = 1

        return ret_code

    def check_fantagraphics_original_dirs(self, volume: int) -> int:
        """Check one volume's original scans are all there and numbered in an unbroken run.

        Args:
            volume: The Fantagraphics volume number.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        fanta_original_image_dir = Path(
            self.comics_database.get_fantagraphics_volume_image_dir(volume)
        )

        num_pages = self.comics_database.get_num_pages_in_fantagraphics_volume(volume)
        faults = check_contiguous_page_numbers(
            [file.stem for file in sorted(fanta_original_image_dir.iterdir())]
        )

        ret_code = 0

        for stem in faults.non_numeric:
            print(
                f'{ERROR_MSG_PREFIX}For volume "{fanta_original_image_dir}",'
                f' original image file is not a page number: "{stem}".'
            )
            ret_code = 1

        for stem, expected_image_num in faults.out_of_order:
            print(
                f'{ERROR_MSG_PREFIX}For volume "{fanta_original_image_dir}",'
                f" expecting image num {expected_image_num} but the original image file"
                f' is out of order: "{stem}".'
            )
            ret_code = 1

        if num_pages != faults.actual_count:
            print(
                f'{ERROR_MSG_PREFIX}For volume "{fanta_original_image_dir}",'
                f" expecting {num_pages} images but got {faults.actual_count} images."
            )
            ret_code = 1

        return ret_code

    def check_all_fixes_and_additions_files(self) -> int:
        """Check every volume's fixes tree and upscayled fixes tree.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        ret_code = 0

        for volume in range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1):
            if self.check_fixes_tree(volume, STANDARD_FIXES) != 0:
                ret_code = 1
            if self.check_fixes_tree(volume, UPSCAYLED_FIXES) != 0:
                ret_code = 1

        return ret_code

    def check_censorship_fixes_csv(self) -> int:
        """Check the censorship-fixes CSV against the edited images in the fixes trees.

        Whole-library rather than per-title: a fix image on a page no ini file references
        would be invisible to a title-scoped walk, and those are exactly the ones worth
        finding.

        Returns:
            0 if the CSV and the fixes trees agree, 1 otherwise.

        """
        logger.info(f'Checking the censorship fixes CSV: "{CENSORSHIP_FIXES_CSV}".')

        try:
            rows = read_censorship_fixes(CENSORSHIP_FIXES_CSV)
        except CensorshipFixesError as e:
            # The CSV ships inside barks_fantagraphics, so an unreadable one is a broken
            # install rather than an unmounted media tree.
            print(f"{ERROR_MSG_PREFIX}{e}")
            logger.error("Could not read the censorship fixes CSV.")
            return 1

        cited_pages = censorship_fix_pages(rows)

        non_comic_pages = self._non_comic_page_nums()

        ret_code = self.check_censorship_fixes_rows(rows)
        for volume in range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1):
            if (
                self.check_censorship_fixes_volume(
                    volume,
                    cited_pages.get(volume, set()),
                    non_comic_pages.get(volume, frozenset()),
                )
                != 0
            ):
                ret_code = 1

        if ret_code == 0:
            logger.info("The censorship fixes CSV matches the fixes trees.")
        else:
            logger.error("The censorship fixes CSV does not match the fixes trees.")

        return ret_code

    def _non_comic_page_nums(self) -> dict[int, frozenset[str]]:
        """Return the page nums belonging to a title that is not a Barks comic, by volume.

        There are only a handful of these - the volumes' essays and articles - so they
        are asked for by name rather than found by walking every title of every volume.

        Returns:
            Volume number to the page nums of its non-comic titles.

        """
        page_nums: dict[int, set[str]] = {}
        for title in NON_COMIC_TITLES:
            try:
                comic = self.comics_database.get_comic_book_for(title)
            except (TitleNotFoundError, FileNotFoundError):
                # Not every one of them is configured in every library.
                continue
            volume = page_nums.setdefault(comic.get_fanta_volume(), set())
            volume.update(page.page_filenames for page in comic.page_images_in_order)

        return {volume: frozenset(nums) for volume, nums in page_nums.items()}

    def check_censorship_fixes_rows(self, rows: list[CensorshipFixRow]) -> int:
        """Check each row against the story it names, and against the other rows.

        Those two columns are worked out from the story and the page within it, so this
        is the CSV agreeing with itself rather than with the trees. A row that has drifted
        points the tree comparison at the wrong page, so it is checked first.

        The rows are checked against each other too: a row written twice, and a story
        whose rows do not agree on where it starts.

        Args:
            rows: The rows, from `read_censorship_fixes`.

        Returns:
            0 if every row agrees with its own story and with the other rows, 1 otherwise.

        """
        ret_code = 0

        for row, count in duplicate_censorship_rows(rows):
            print(_censorship_duplicate_row_msg(row, count))
            ret_code = 1
        pages_by_title: dict[str, CensorshipStoryPages | None] = {}
        page_pairs: dict[str, list[tuple[str, str]]] = {}

        for row in rows:
            page_pairs.setdefault(row.story, []).append((row.comic_page, row.fanta_page))

            if row.story not in pages_by_title:
                try:
                    title = resolve_censorship_story(self.comics_database, row.story)
                    pages_by_title[row.story] = censorship_story_pages(self.comics_database, title)
                except (CensorshipFixesError, TitleNotFoundError):
                    pages_by_title[row.story] = None

            pages = pages_by_title[row.story]
            facts = CensorshipRowFacts(
                stored_volume=row.volume,
                stored_image=row.image,
                stored_comic_page=row.comic_page,
                expected_volume=None if pages is None else pages.volume,
                expected_image=None if pages is None else pages.body_images.get(row.comic_page),
                image_is_unnumbered_page=(
                    pages is not None and row.image in pages.unnumbered_images
                ),
                stored_fanta_page=row.fanta_page,
                expected_fanta_page=get_printed_page(row.volume, row.image) or "",
            )

            fault = classify_censorship_row(facts)
            if fault is not None:
                print(_censorship_row_fault_msg(fault, row, facts))
                ret_code = 1

        for story, pairs in page_pairs.items():
            # Both page numbers advance one per page, so one story implies one offset -
            # give or take a page restored into the middle of it, which steps the rest.
            if story_page_offsets_disagree(pairs):
                offsets = story_page_offsets(pairs)
                print(
                    f'{ERROR_MSG_PREFIX}The censorship fixes rows for "{story}" do not'
                    f" agree on where the story starts: its printed page runs"
                    f" {sorted(offsets)} ahead of its comic page on different rows."
                )
                ret_code = 1

        return ret_code

    def check_censorship_fixes_volume(
        self, volume: int, cited_pages: set[str], non_comic_pages: frozenset[str]
    ) -> int:
        """Check one volume's fixed pages against the pages the CSV records.

        Args:
            volume: The Fantagraphics volume.
            cited_pages: The page nums the CSV records a fix for in this volume.
            non_comic_pages: The page nums belonging to the volume's essays and articles,
                which need no row of their own.

        Returns:
            0 if the CSV and this volume's fixes trees agree, 1 otherwise.

        """
        original_image_dir = self.comics_database.get_fantagraphics_volume_image_dir(volume)

        # Keyed by page num so a finding can name the file. A page in both trees is
        # itself a fault, reported by `check_fixes_tree`, so which copy wins here is
        # not worth choosing between.
        edited_pages: dict[str, Path] = {}
        for spec in (STANDARD_FIXES, UPSCAYLED_FIXES):
            _root_dir, images_dir, _other_tree_dir = self._fixes_tree_dirs(volume, spec)
            if not images_dir.is_dir():
                # Already reported by `check_basic_fixes`; nothing to add here.
                continue
            # An edit replaces a scan; a page with no scan behind it was added to the
            # volume, and additions are not censorship fixes.
            edited_pages.update(
                {
                    page_num: file
                    for page_num, file in iter_fix_images(images_dir, spec)
                    if (original_image_dir / (page_num + JPG_FILE_EXT)).is_file()
                }
            )

        ret_code = 0
        for page_num in sorted(cited_pages | set(edited_pages)):
            facts = CensorshipPageFacts(
                cited_in_csv=page_num in cited_pages,
                has_edited_image=page_num in edited_pages,
                added_page_allowed=ComicBook.is_fixes_special_case_added(volume, page_num),
                page_is_non_comic=page_num in non_comic_pages,
            )
            fault = classify_censorship_page(facts)
            if fault is None:
                continue

            print(_censorship_fault_msg(fault, volume, page_num, edited_pages.get(page_num)))
            ret_code = 1

        return ret_code

    def _fixes_tree_dirs(self, volume: int, spec: FixesTreeSpec) -> tuple[Path, Path, Path]:
        """Return one tree's `(root, images, other tree's images)` directories.

        Args:
            volume: The Fantagraphics volume.
            spec: Which of the two trees.

        Returns:
            The tree's root and image dirs, and the conflicting tree's image dir.

        """
        database = self.comics_database
        if spec is UPSCAYLED_FIXES:
            return (
                database.get_fantagraphics_upscayled_fixes_volume_dir(volume),
                database.get_fantagraphics_upscayled_fixes_volume_image_dir(volume),
                database.get_fantagraphics_fixes_volume_image_dir(volume),
            )

        return (
            database.get_fantagraphics_fixes_volume_dir(volume),
            database.get_fantagraphics_fixes_volume_image_dir(volume),
            database.get_fantagraphics_upscayled_fixes_volume_image_dir(volume),
        )

    def check_fixes_tree(self, volume: int, spec: FixesTreeSpec) -> int:
        """Check one volume's fixes tree against that tree's policy.

        Args:
            volume: The Fantagraphics volume.
            spec: Which of the two trees, and its naming and pairing rules.

        Returns:
            0 if every file in the tree belongs there, 1 otherwise.

        """
        original_image_dir = self.comics_database.get_fantagraphics_volume_image_dir(volume)
        root_dir, images_dir, other_tree_dir = self._fixes_tree_dirs(volume, spec)

        if self.check_basic_fixes(spec, root_dir, images_dir) != 0:
            return 1

        # Per-volume, so built once rather than per fixes file - and only for the
        # standard tree, the only one with an added-pages band. Building it loads every
        # ini in the volume, which the upscayled pass then never looked at.
        policy = (
            AddedPagePolicy(
                self.comics_database.get_num_pages_in_fantagraphics_volume(volume),
                get_collection_page_nums(volume),
                self._get_used_page_nums(volume),
            )
            if spec is STANDARD_FIXES
            else None
        )

        ret_code = 0
        for file in sorted(images_dir.iterdir()):
            if file.is_dir() and is_expected_subdir(file.name, spec):
                continue

            is_note = _is_fixes_note(file)
            stem = file.name[: -len(FIXES_NOTE_SUFFIX)] if is_note else file.stem
            original_file = original_image_dir / (stem + JPG_FILE_EXT)

            if is_second_of_fixes_pair(file, spec):
                # Each file passes on its own, so the pair went unreported until a
                # build - or this check's own staging gate - refused it.
                print(
                    f"{ERROR_MSG_PREFIX}Page {stem} has both a {JPG_FILE_EXT} and a"
                    f' {PNG_FILE_EXT} {spec.tree_label} file: "{file}".\n'
                    f"{BLANK_ERR_MSG_PREFIX}Which one replaces the original cannot be"
                    f" told, and the build refuses the pair. Remove one.",
                )
                ret_code = 1

            if policy is None:
                # The upscayled tree has no added-pages band of its own: a page with no
                # original is allowed only where the database says one was added.
                added_fault = None
                added_page_allowed = ComicBook.is_fixes_special_case_added(volume, stem)
            else:
                added_fault = policy.classify(stem)
                added_page_allowed = added_fault is None

            facts = FixesFileFacts(
                is_note=is_note,
                note_pair_present=any(
                    (images_dir / (stem + ext)).is_file() for ext in spec.allowed_exts
                ),
                original_exists=original_file.is_file(),
                present_in_other_tree=any(
                    (other_tree_dir / (stem + ext)).is_file()
                    for ext in (JPG_FILE_EXT, PNG_FILE_EXT)
                ),
                added_page_allowed=added_page_allowed,
            )

            fault = classify_fixes_file(file.suffix, spec, facts)
            if fault is None:
                continue

            if (
                explain_as_added_page(fault, spec, added_fault)
                and added_fault is not None
                and policy is not None
            ):
                print(_added_fixes_fault_msg(added_fault, spec, file, policy))
            else:
                print(_fixes_fault_msg(fault, spec, file, original_file))
            ret_code = 1

        return ret_code

    def check_basic_fixes(self, spec: FixesTreeSpec, root_dir: Path, images_dir: Path) -> int:
        """Check a fixes tree's own shape before looking at what is in it.

        Each tree checks its own directories. The upscayled check used to test the
        *standard* fixes dir while naming the upscayled one in the message, so the
        upscayled tree's own existence was never actually checked.

        Args:
            spec: Which of the two trees.
            root_dir: The tree's volume root, which should hold only the images dir.
            images_dir: The tree's images dir.

        Returns:
            0 if the tree is shaped correctly, 1 otherwise.

        """
        if self._get_num_files_in_dir(root_dir) != 1:
            print(f'{ERROR_MSG_PREFIX}Directory "{root_dir}" has too many files.')
            return 1

        if not images_dir.is_dir():
            print(
                f'{ERROR_MSG_PREFIX}Could not find {spec.tree_label} directory: "{images_dir}".',
            )
            return 1

        return 0

    def _get_used_page_nums(self, volume: int) -> frozenset[str]:
        """Return every original page num referenced by an ini file in this volume.

        Uses `page_images_in_order`, not `config_page_images`: ini page keys may be
        ranges ("005-012"), and only the former has them expanded to one entry per
        page. The synthetic collections need no special case here - the database
        injects their staged pages into the comic's page list at load time, so those
        pages already count as used.
        """
        used: set[str] = set()

        for title, _info in self.comics_database.get_configured_titles_in_fantagraphics_volumes(
            [volume]
        ):
            comic = self._load_comic(title)
            if comic is None:
                continue
            used.update(page.page_filenames for page in comic.page_images_in_order)

        return frozenset(used)

    def check_panel_overrides(self, titles: list[str]) -> int:
        """Check every hand-made panel override is read, and is of the page it is filed under.

        Args:
            titles: The titles this run checks; empty for every title. Only their volumes'
                overrides are checked.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        logger.success("Checking the panel overrides.")

        volumes = (
            sorted({self.comics_database.get_fanta_volume_int(title) for title in titles})
            if titles
            else range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1)
        )

        findings = [f for volume in volumes for f in self._find_bad_panel_overrides(volume)]
        for finding in findings:
            print(
                f'{ERROR_MSG_PREFIX}The panel override "{get_relpath(finding.file)}"\n'
                f"{BLANK_ERR_MSG_PREFIX}{finding.fault}.\n"
                f"{BLANK_ERR_MSG_PREFIX}{finding.advice}",
            )

        return 1 if findings else 0

    def _find_bad_panel_overrides(self, volume: int) -> list[OverrideFinding]:
        database = self.comics_database
        fixes_dir = database.get_fantagraphics_fixes_volume_image_dir(volume)
        bounded_dir = fixes_dir / BOUNDED_SUBDIR
        if not bounded_dir.is_dir():
            return []
        files = sorted(bounded_dir.iterdir())

        # A fix replaces the original scan it shares a page number with.
        scans = {
            file.stem: file
            for image_dir in (database.get_fantagraphics_volume_image_dir(volume), fixes_dir)
            for file in sorted(image_dir.iterdir())
            if file.suffix in (JPG_FILE_EXT, PNG_FILE_EXT)
        }

        return [
            *find_unread_overrides(volume, files, self._get_segmented_page_nums(volume)),
            *find_overrides_of_another_page(files, scans),
            *find_bad_outlines(files),
        ]

    def _get_segmented_page_nums(self, volume: int) -> frozenset[str]:
        """Return the pages of a volume that have panel segments made for them.

        A one-pager has no ini file, so the titles' pages do not include it.
        """
        page_nums = {
            get_page_str(page)
            for home_volume, page in map(get_one_pager_fanta_vol_and_page, get_located_one_pagers())
            if home_volume == volume and page is not None
        }

        for title, _info in self.comics_database.get_configured_titles_in_fantagraphics_volumes(
            [volume]
        ):
            comic = self._load_comic(title)
            if comic is not None:
                page_nums.update(
                    page.page_filenames
                    for page in comic.page_images_in_order
                    if page.page_type in RESTORABLE_PAGE_TYPES
                )

        return frozenset(page_nums)

    @staticmethod
    def _get_num_files_in_dir(dir_path: Path) -> int:
        return len(list(dir_path.iterdir()))

    def check_folder_and_contents_are_readonly(self, dir_path: Path) -> int:
        """Check that a directory and everything under it is read-only.

        The directory itself is checked here, by the call that was given it, and each
        entry is then either recursed into or checked as a file - never both. A
        writable directory whose contents were fine used to fall through and be
        reported a second time as a "File", and the directory first passed in was
        checked by nobody.

        Args:
            dir_path: The directory to check.

        Returns:
            0 if nothing is writable, 1 otherwise.

        """
        ret_code = 0

        if dir_path.stat().st_mode & stat.S_IWRITE:
            print(f'{ERROR_MSG_PREFIX}Directory "{dir_path}" is not readonly.')
            ret_code = 1

        for file_path in sorted(dir_path.iterdir()):
            if file_path.is_dir():
                if self.check_folder_and_contents_are_readonly(file_path) != 0:
                    ret_code = 1
            elif file_path.stat().st_mode & stat.S_IWRITE:
                print(f'{ERROR_MSG_PREFIX}File "{file_path}" is not readonly.')
                ret_code = 1

        return ret_code

    def check_directory_structure(self) -> int:
        """Check every volume has its original directory and each of its derived ones.

        Returns:
            0 if every directory is there, 1 otherwise.

        """
        logger.info("Check complete directory structure.")

        database = self.comics_database
        volume_dir_getters = [
            database.get_fantagraphics_upscayled_volume_image_dir,
            database.get_fantagraphics_restored_volume_image_dir,
            database.get_fantagraphics_restored_upscayled_volume_image_dir,
            database.get_fantagraphics_restored_svg_volume_image_dir,
            database.get_fantagraphics_restored_ocr_raw_volume_dir,
            database.get_fantagraphics_fixes_volume_image_dir,
            database.get_fantagraphics_upscayled_fixes_volume_image_dir,
            database.get_fantagraphics_fixes_scraps_volume_image_dir,
            database.get_fantagraphics_panel_segments_volume_dir,
        ]

        ret_code = 0
        missing_originals = []
        for volume in range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1):
            # The original tree is checked separately from the derived trees above
            # because it is the one directory nothing creates for us. Every other dir
            # here is made by `make_all_fantagraphics_directories`, so a volume whose
            # `VOLUME_nn` constant disagrees with its directory on disk still passes the
            # loop below - the derived dirs all exist, under the wrong name - while every
            # source lookup for that volume silently misses.
            if not self._found_dir(database.get_fantagraphics_volume_image_dir(volume)):
                missing_originals.append(volume)
                ret_code = 1

            for get_dir in volume_dir_getters:
                if not self._found_dir(get_dir(volume)):
                    ret_code = 1

        if missing_originals:
            volumes = ", ".join(str(volume) for volume in missing_originals)
            logger.error(
                f"No original images dir for volume(s) {volumes}. Check each one's"
                f" VOLUME_nn constant names its actual directory in the"
                f' "{database.get_fantagraphics_original_root_dir()}" tree.'
            )

        if ret_code == 0:
            logger.info("The directory structure is correct.")
        else:
            logger.error("There were issues with the directory structure.")

        return ret_code

    @staticmethod
    def _found_dir(dir_path: Path) -> bool:
        if not dir_path.is_dir():
            print(f'{ERROR_MSG_PREFIX}Could not find directory "{dir_path}".')
            return False
        return True

    def check_staged_collection_links(self, titles: list[str]) -> int:
        """Check the synthetic collections' staged links still agree with their sources.

        Every other check here asks whether a file exists and whether it is newer than
        another file. None of that can catch a staged link pointing at the *wrong*
        source: a wrong-but-present source looks perfectly up to date, and the page
        built from it is a valid image - just of the wrong gag. So the staging layer is
        checked against the location tables it was generated from.

        The failure this guards is silent and destructive. A one-pager or cover
        inserted into (or removed from) ONE_PAGER_LOCATIONS/COVER_LOCATIONS shifts the
        collection page of every later member, because the page is `base + index`. Skip
        the restage and the on-disk links stay attached to the old page numbers, so the
        built cbz shows members under each other's pages.

        The links are checked on every run - they are cheap, and a stale one is wrong
        whatever this run was asked about. The real files' content is checked only for a
        collection the run covers: every title, or a volume or title list that includes it.

        Args:
            titles: The titles this run checks; empty for every title.

        Returns:
            0 if every collection's staging is consistent, 1 otherwise.

        """
        logger.info("Checking the synthetic collections' staged links.")

        ret_code = 0
        for collection, get_links_by_title in (
            (Titles.ALL_ONE_PAGERS, get_one_pager_staged_links),
            (Titles.ALL_COVERS, get_cover_staged_links),
        ):
            try:
                links_by_title = get_links_by_title(self.comics_database)
            except FixesPairError as e:
                # Which file a member is staged from cannot be worked out, so neither
                # can whether its link is right.
                print(
                    f"{ERROR_MSG_PREFIX}Cannot check the staged links of"
                    f' "{ENUM_TO_STR_TITLE[collection]}": {e}\n'
                    f"{BLANK_ERR_MSG_PREFIX}Remove whichever of the two is not the fix.",
                )
                ret_code = 1
                continue

            check_content = self._check_slot_content and (
                not titles or ENUM_TO_STR_TITLE[collection] in titles
            )
            ret = check_collection_staged_links(
                collection, links_by_title, check_content=check_content
            )
            if ret != 0:
                ret_code = 1

        if ret_code == 0:
            logger.info("All staged collection links are consistent.")
        else:
            logger.error("Some staged collection links were inconsistent.")

        return ret_code

    def check_ini_files_match_series_info(self) -> int:
        """Check every title with an ini file is a title SERIES_INFO knows.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        logger.info("Checking ini file titles match series info.")

        ret_code = 0

        for volume in range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1):
            titles_and_info = self.comics_database.get_configured_titles_in_fantagraphics_volumes(
                [volume]
            )
            ini_titles = {t[0] for t in titles_and_info}
            titles_and_info = self.comics_database.get_all_titles_in_fantagraphics_volumes([volume])
            series_info_titles = {t[0] for t in titles_and_info}
            for ini_title in sorted(ini_titles - series_info_titles):
                print(
                    f"{ERROR_MSG_PREFIX}For volume {volume}, ini title is not"
                    f' in SERIES_INFO: "{ini_title}".',
                )
                ret_code = 1

            # Deliberately one-directional. The reverse - a SERIES_INFO title with no ini
            # file - is not a fault: SERIES_INFO covers the whole Barks corpus and the ini
            # files are written per story as each is worked on, so the difference is
            # outstanding work rather than an inconsistency. Reporting it turned out to be
            # 215 findings across the library, which would bury the real ones.

        if ret_code == 0:
            logger.info("All ini file titles match series info.")
        else:
            logger.error("There were some ini file titles not in series info.")

        return ret_code

    def check_no_unexpected_files(self) -> int:
        """Check the comics tree holds nothing but what the configured titles account for.

        Returns:
            0 if nothing was found or the check is turned off, 1 otherwise.

        """
        logger.info("Check no unexpected files.")

        if not self._check_for_unexpected_files:
            logger.info("Check unexpected flag turned off. Not checking.")
            return 0

        ret_code = 0

        extra_srce_dirs = [
            self.comics_database.get_root_dir("Fantagraphics-alternate-downloads"),
            self.comics_database.get_root_dir("Fantagraphics-censorship-fixes"),
            # The panel tags barks-ocr writes (its `PANEL_TAGS_DIRNAME`).
            self.comics_database.get_root_dir("Fantagraphics-restored-panel-tags"),
            self.comics_database.get_root_dir("Articles"),
            self.comics_database.get_root_dir("Barks Panels Pngs"),
            # The panels as they were before the reader's `scripts/antialias_panels.py`
            # smoothed them: its undo, and its record of which files are done.
            self.comics_database.get_root_dir("Barks Panels Pngs - originals before smoothing"),
            self.comics_database.get_root_dir("Books"),
            self.comics_database.get_root_dir("Bugs"),
            self.comics_database.get_root_dir("CBL_Index"),
            self.comics_database.get_root_dir("Comics Scans"),
            self.comics_database.get_root_dir("Compleat Barks Disney Reader"),
            self.comics_database.get_root_dir("Glk Covers"),
            self.comics_database.get_root_dir("Misc"),
            self.comics_database.get_root_dir("Not-controversial-restored"),
            self.comics_database.get_root_dir("Paintings"),
            self.comics_database.get_root_dir("Projects"),
            THE_COMICS_DIR,
            RESTORE_LEDGER_FILE,
            UPSCALE_LEDGER_FILE,
        ]

        # These are the artifact tree roots, not per-volume directories: every one of
        # these getters takes no volume argument. They used to be appended inside a loop
        # over all thirty volumes - and into `extra_srce_dirs` itself rather than a copy
        # - so the list held thirty identical runs of the same ten paths.
        database = self.comics_database
        srce_dirs = [
            *extra_srce_dirs,
            database.get_fantagraphics_original_root_dir(),
            database.get_fantagraphics_upscayled_root_dir(),
            database.get_fantagraphics_restored_root_dir(),
            database.get_fantagraphics_restored_upscayled_root_dir(),
            database.get_fantagraphics_restored_svg_root_dir(),
            database.get_fantagraphics_restored_ocr_root_dir(),
            database.get_fantagraphics_fixes_root_dir(),
            database.get_fantagraphics_upscayled_fixes_root_dir(),
            database.get_fantagraphics_fixes_scraps_root_dir(),
            database.get_fantagraphics_panel_segments_root_dir(),
        ]

        dest_dirs = []
        zip_files = []
        zip_series_symlink_dirs = set()
        zip_series_symlinks = []
        zip_year_symlink_dirs = set()
        zip_year_symlinks = []
        for title in self.comics_database.get_all_story_titles():
            comic = self._load_comic(title)
            if comic is None:
                continue

            dest_dirs.append((self.comics_database.get_ini_file(title), comic.get_dest_dir()))
            zip_files.append(comic.get_dest_comic_zip())
            zip_series_symlink_dirs.add(comic.get_dest_series_zip_symlink_dir())
            zip_series_symlinks.append(comic.get_dest_series_comic_zip_symlink())
            zip_year_symlink_dirs.add(comic.get_dest_year_zip_symlink_dir())
            zip_year_symlinks.append(comic.get_dest_year_comic_zip_symlink())

        if (
            self.check_unexpected_files(
                srce_dirs,
                dest_dirs,
                zip_files,
                zip_series_symlink_dirs,
                zip_series_symlinks,
                zip_year_symlink_dirs,
                zip_year_symlinks,
            )
            != 0
        ):
            ret_code = 1

        if self.check_source_tree_contents() != 0:
            ret_code = 1

        if self.check_fixes_root_volume_dirs() != 0:
            ret_code = 1

        if ret_code == 0:
            logger.info("There are no unexpected files.")
        else:
            logger.error("There were some unexpected or missing files.")

        return ret_code

    def _source_trees(self) -> list[tuple[SourceTreeSpec, Path, list[tuple[int, Path]]]]:
        """Return each source tree's spec, root, and numbered expected volume directories."""
        database = self.comics_database
        trees = [
            (
                ORIGINAL_TREE,
                database.get_fantagraphics_original_root_dir(),
                database.get_fantagraphics_volume_dir,
            ),
            (
                UPSCAYLED_TREE,
                database.get_fantagraphics_upscayled_root_dir(),
                database.get_fantagraphics_upscayled_volume_dir,
            ),
            (
                RESTORED_TREE,
                database.get_fantagraphics_restored_root_dir(),
                database.get_fantagraphics_restored_volume_dir,
            ),
            (
                RESTORED_UPSCAYLED_TREE,
                database.get_fantagraphics_restored_upscayled_root_dir(),
                database.get_fantagraphics_restored_upscayled_volume_dir,
            ),
            (
                RESTORED_SVG_TREE,
                database.get_fantagraphics_restored_svg_root_dir(),
                database.get_fantagraphics_restored_svg_volume_dir,
            ),
            (
                PANEL_SEGMENTS_TREE,
                database.get_fantagraphics_panel_segments_root_dir(),
                database.get_fantagraphics_panel_segments_volume_dir,
            ),
        ]

        volumes = range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1)
        return [
            (spec, root_dir, [(volume, get_volume_dir(volume)) for volume in volumes])
            for spec, root_dir, get_volume_dir in trees
        ]

    def _hand_restored_page_nums(self) -> dict[int, dict[str, str]]:
        """Map each volume to the page nums the hand-restored titles occupy in it.

        Each tree's `HandRestoredPolicy` says what to do with them. The png pipeline
        trees must not hold these pages: the build reads the hand-restored titles out
        of the fixes tree, so pipeline output for them is dead weight - and worse, it
        looks exactly like a page the pipeline still owns, inviting a re-run to
        "finish" a title that is finished. The svg tree must hold every one of them:
        it is where the hand-restoration work itself lives.

        Returns:
            `{volume: {page num: title}}`, the title kept for the error message.

        """
        pages_by_volume: dict[int, dict[str, str]] = {}

        for title in HAND_RESTORED_TITLES:
            comic = self._load_comic(title)
            if comic is None:
                continue
            volume_pages = pages_by_volume.setdefault(comic.fanta_book.volume, {})
            for page in comic.page_images_in_order:
                if page.page_type in RESTORABLE_PAGE_TYPES:
                    volume_pages[page.page_filenames] = title

        return pages_by_volume

    def check_source_tree_contents(self) -> int:
        """Sweep the six source trees for entries that belong to no volume.

        Recursive, unlike the root-level sweep of `BARKS_ROOT_DIR`: the tree root may
        hold only the volume directories, a volume only its `images` subdirectory (plus
        any files the spec allows beside it), and the page directory only numbered page
        files in the tree's extensions. This is what catches a copied volume directory,
        an `OLD/` backup tree, or a `144.png.corrupt-bak` beside the real page.

        The hand-restored titles' pages are also graded, per each tree's policy: banned
        from the png pipeline trees, whose output for them the build will never read,
        and required in the svg tree, which holds the hand-restoration work itself.

        Returns:
            0 if every tree holds only what it should, 1 otherwise.

        """
        ret_code = 0
        hand_restored_pages = self._hand_restored_page_nums()

        for spec, root_dir, volume_dirs in self._source_trees():
            if self.check_files_in_dir(spec.label, root_dir, [d for _, d in volume_dirs]) != 0:
                ret_code = 1

            for volume, volume_dir in volume_dirs:
                pages = hand_restored_pages.get(volume, {})
                if self._check_source_volume_dir(spec, volume_dir, pages) != 0:
                    ret_code = 1

        return ret_code

    def _check_source_volume_dir(
        self, spec: SourceTreeSpec, volume_dir: Path, hand_restored_pages: Mapping[str, str]
    ) -> int:
        """Check one volume directory of a source tree, down to its page files."""
        ret_code = 0

        page_dir = volume_dir
        if spec.has_images_subdir:
            allowed = [volume_dir / IMAGES_SUBDIR] + [
                volume_dir / name for name in sorted(spec.extra_volume_files)
            ]
            if self.check_files_in_dir(spec.label, volume_dir, allowed) != 0:
                ret_code = 1
            page_dir = volume_dir / IMAGES_SUBDIR

        banned = hand_restored_pages if spec.hand_restored is HandRestoredPolicy.BANNED else {}
        if self.check_page_files_in_dir(spec.label, page_dir, spec.page_file_exts, banned) != 0:
            ret_code = 1

        # Guarded on the directory: if it is missing entirely, the sweep above already
        # said so once, and ten more "missing" lines would not say it better.
        if (
            spec.hand_restored is HandRestoredPolicy.REQUIRED
            and page_dir.is_dir()
            and self.check_hand_restored_files_exist(
                spec.label, page_dir, spec.page_file_exts, hand_restored_pages
            )
            != 0
        ):
            ret_code = 1

        return ret_code

    @staticmethod
    def check_hand_restored_files_exist(
        file_type: str,
        page_dir: Path,
        required_exts: tuple[str, ...],
        hand_restored_pages: Mapping[str, str],
    ) -> int:
        """Check every hand-restored page is present in each of the tree's extensions.

        Every extension, not any: the svg tree pairs each hand-drawn `.svg` with its
        rendered `.svg.png`, and a page missing either half is incomplete.

        Args:
            file_type: What to call the tree in a message.
            page_dir: The directory holding the pages.
            required_exts: The extensions each page must be present in.
            hand_restored_pages: Page nums that must be here, mapped to the
                hand-restored title they belong to.

        Returns:
            0 if every required file exists, 1 otherwise.

        """
        ret_code = 0

        for page_num, title in sorted(hand_restored_pages.items()):
            for ext in required_exts:
                file = page_dir / (page_num + ext)
                if not file.is_file():
                    print(
                        f'{ERROR_MSG_PREFIX}The {file_type} page file "{file}" is missing.\n'
                        f'{BLANK_ERR_MSG_PREFIX}"{title}" is hand-restored and this tree'
                        f" holds the hand-restoration work, so every page must be here.",
                    )
                    ret_code = 1

        return ret_code

    @staticmethod
    def check_page_files_in_dir(
        file_type: str,
        dir_path: Path,
        allowed_exts: tuple[str, ...],
        hand_restored_pages: Mapping[str, str] | None = None,
    ) -> int:
        """Check a page directory holds only numbered page files in the allowed extensions.

        Args:
            file_type: What to call the tree in a message.
            dir_path: The directory holding the pages.
            allowed_exts: The extensions a page in this tree may carry.
            hand_restored_pages: Page nums that must not appear here at all, mapped to
                the hand-restored title they belong to.

        Returns:
            0 if every entry is a page file that belongs here, 1 otherwise.

        """
        if not dir_path.is_dir():
            print(f'{ERROR_MSG_PREFIX}The directory "{dir_path}" is missing.')
            return 1

        banned_pages = hand_restored_pages or {}

        ret_code = 0
        for entry in sorted(dir_path.iterdir()):
            if entry.is_dir():
                print(f'{ERROR_MSG_PREFIX}The {file_type} directory "{entry}" was unexpected.')
                ret_code = 1
                continue

            page_num = get_page_file_num(entry.name, allowed_exts)
            if page_num is None:
                print(f'{ERROR_MSG_PREFIX}The {file_type} page file "{entry}" was unexpected.')
                ret_code = 1
            elif page_num in banned_pages:
                print(
                    f'{ERROR_MSG_PREFIX}The {file_type} page file "{entry}" was unexpected.\n'
                    f'{BLANK_ERR_MSG_PREFIX}"{banned_pages[page_num]}" is hand-restored'
                    f" and is built from the fixes tree, so nothing reads this file.",
                )
                ret_code = 1

        return ret_code

    def check_fixes_root_volume_dirs(self) -> int:
        """Check the two fixes roots hold exactly the volume directories.

        Root level only, by design - the *contents* of each fixes volume are graded
        against the fixes policy by `check_fixes_tree`, which knows what a fix is. This
        check only catches an entry at the root that is not a volume at all.

        Returns:
            0 if both roots hold only volume directories, 1 otherwise.

        """
        database = self.comics_database
        volumes = range(FIRST_VOLUME_NUMBER, LAST_VOLUME_NUMBER + 1)
        ret_code = 0

        for spec, root_dir, get_volume_dir in (
            (
                STANDARD_FIXES,
                database.get_fantagraphics_fixes_root_dir(),
                database.get_fantagraphics_fixes_volume_dir,
            ),
            (
                UPSCAYLED_FIXES,
                database.get_fantagraphics_upscayled_fixes_root_dir(),
                database.get_fantagraphics_upscayled_fixes_volume_dir,
            ),
        ):
            allowed = [get_volume_dir(volume) for volume in volumes]
            if self.check_files_in_dir(spec.tree_label, root_dir, allowed) != 0:
                ret_code = 1

        return ret_code

    def check_single_title(self, title: str) -> int:
        """Check one title, turning anything that stops the check into a finding.

        Args:
            title: The story title.

        Returns:
            0 if the title has no problems, 1 otherwise.

        """
        comic = self._load_comic(title)
        if comic is None:
            return 1

        try:
            title_str = get_safe_title(comic.get_comic_title())

            # The attributes are read from the ini alone, so they are checked whatever
            # the structure check found: chained with `or`, a hash mismatch hid them
            # until the rebuild that cleared it, and it took a second run to see both.
            # The out-of-date check stays behind the structure check - against a title
            # that is unbuilt, or built from another ini, every dest file is a finding
            # and none of them says more than the structure fault already has.
            structure_failed = self.check_comic_structure(comic, title_str) != 0
            attributes_failed = self.check_story_attributes(comic, title_str) != 0
            if structure_failed or attributes_failed or self.check_out_of_date_files(comic) != 0:
                return 1
        except Exception as e:  # noqa: BLE001
            # The backstop. A known kind of damage is reported by the check that met it;
            # anything else is a bug in a check or damage nobody has seen yet, so it
            # keeps its traceback - but it costs this title its result, not every title
            # after it theirs.
            logger.exception(f'Unexpected error checking "{title}":')
            print(
                f'\n{ERROR_MSG_PREFIX}The check of "{title}" did not finish.\n'
                f"{BLANK_ERR_MSG_PREFIX}{error_summary(e)}",
            )
            return 1

        return 0

    def check_titles_by_volume(self, titles: list[str]) -> int:
        """Check the titles a volume at a time, logging a line as each volume finishes.

        Run at SUCCESS log level, a whole-library check is otherwise silent until the very
        end, so each volume's line is logged at that level whatever its outcome. Titles
        keep their given order within a volume.

        Args:
            titles: The titles to check.

        Returns:
            0 if every title passed, 1 otherwise.

        """
        titles_by_volume: dict[int, list[str]] = defaultdict(list)
        for title in titles:
            titles_by_volume[self.comics_database.get_fanta_volume_int(title)].append(title)

        ret_code = 0
        for volume in sorted(titles_by_volume):
            volume_titles = titles_by_volume[volume]
            num_failed = sum(self.check_single_title(title) != 0 for title in volume_titles)
            if num_failed:
                ret_code = 1
            outcome = f"{num_failed} with problems" if num_failed else "no problems"
            logger.success(f"Volume {volume}: checked {len(volume_titles)} title(s), {outcome}.")

        return ret_code

    def check_comic_structure(self, comic: ComicBook, title_str: str) -> int:
        """Check a comic has more than one page and was built from its ini as it now is.

        Args:
            comic: The comic to check.
            title_str: The title to name in a finding.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        num_pages = get_total_num_pages(comic)
        if (num_pages <= 1) and (comic.get_title_enum() not in NON_COMIC_TITLES):
            print(f'\n{ERROR_MSG_PREFIX}For "{title_str}", the page count is too small.')
            return 1

        errors = HashErrors()
        if self.check_hashes(comic, errors) != 0:
            self.print_hash_errors(errors)
            return 1

        logger.info(f'There are no structural problems with "{title_str}".')
        return 0

    @staticmethod
    def check_story_attributes(comic: ComicBook, title_str: str) -> int:
        """Check a story scripted by someone other than Barks is filed under MISC.

        Args:
            comic: The comic to check.
            title_str: The title to name in a finding.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        if (
            ("script" in comic.extra_pub_info.lower())
            and (comic.fanta_info.series_name != SERIES_MISC)
            and (comic.get_title_enum() not in STORIES_WITH_NON_BARKS_SCRIPTS_THAT_ARE_OK)
        ):
            print(f'\n{ERROR_MSG_PREFIX}For "{title_str}", script not by Barks should be in MISC.')
            return 1

        logger.info(f'There are no story attribute problems with "{title_str}".')
        return 0

    @staticmethod
    def check_hashes(comic: ComicBook, errors: HashErrors) -> int:
        """Compare the ini's hash with the one recorded in the comic's metadata when built.

        Args:
            comic: The comic to check.
            errors: Where the fault, if there is one, is recorded.

        Returns:
            0 if the hashes agree, 1 otherwise.

        """
        ini_hash = get_hash_str(comic.ini_file)
        metadata_file = comic.get_metadata_filepath()
        if not metadata_file.is_file():
            # A configured title with no metadata has not been built. That is a
            # finding to report, not a reason to abort the whole run.
            errors.metadata_file = metadata_file
            return 1

        try:
            metadata = json.loads(metadata_file.read_text())
        except (OSError, ValueError) as e:
            # A truncated or bit-flipped file. One title's finding, like the missing
            # file above - it used to end the whole run with a traceback.
            errors.metadata_unreadable = (metadata_file, error_summary(e))
            return 1
        if not isinstance(metadata, dict):
            errors.metadata_unreadable = (metadata_file, "its top-level value is not an object")
            return 1

        if "ini_hash" not in metadata:
            # Reported, not warned past. This hash is now the *only* check on the ini -
            # `dating_dependencies` drops its timestamp deliberately - so a comic whose
            # metadata predates the hash being recorded would otherwise have its ini
            # checked by nothing at all. Rebuilding records it.
            errors.metadata_missing_hash = metadata_file
            return 1

        metadata_hash = metadata["ini_hash"]
        if ini_hash != metadata_hash:
            errors.expected_hash = metadata_hash
            errors.file_to_hash = comic.ini_file
            errors.file_hash = ini_hash
            return 1

        return 0

    @staticmethod
    def print_hash_errors(errors: HashErrors) -> None:
        """Print the fault `check_hashes` recorded.

        Args:
            errors: The recorded fault.

        """
        if errors.metadata_file is not None:
            print(
                f"{ERROR_MSG_PREFIX}Comic has not been built - there is no"
                f' metadata file: "{errors.metadata_file}".',
            )
            return

        if errors.metadata_unreadable is not None:
            metadata_file, reason = errors.metadata_unreadable
            print(
                f"{ERROR_MSG_PREFIX}Comic metadata file cannot be read - rebuild it:"
                f' "{metadata_file}".\n'
                f"{BLANK_ERR_MSG_PREFIX}{reason}",
            )
            return

        if errors.metadata_missing_hash is not None:
            print(
                f"{ERROR_MSG_PREFIX}Comic metadata records no ini hash, so its ini file"
                f' is unchecked - rebuild it: "{errors.metadata_missing_hash}".',
            )
            return

        print(
            f'{ERROR_MSG_PREFIX}Hash mismatch for "{errors.file_to_hash}":'
            f' expected hash = "{errors.expected_hash}", file hash = "{errors.file_hash}".',
        )

    @staticmethod
    def get_unresolvable_srce_file_errors(comic: ComicBook) -> list[str]:
        """Return a message for every page of a title whose source file will not resolve.

        `get_sorted_srce_and_dest_pages` resolves the whole title in one go and raises on
        the first page it cannot find, so a title with several unrestored pages named one
        of them and said nothing about the others - and nothing about anything else
        either, since the page list it gave up on is what every other per-page check
        reads. Volume 4's pages 098 and 099 were the case that showed it: both were
        missing from the restored tree, and only 098 was ever mentioned.

        Resolution goes through `get_full_srce_filepath`, the same call the page list
        makes, rather than a copy of it - so the pages this passes are exactly
        the pages the build would resolve, including the title and blank pages that never
        touch the disk.

        Args:
            comic: The title to sweep.

        Returns:
            One message per unresolvable page, in page order, empty if every page
            resolves.

        """
        try:
            required_pages = get_required_pages_in_order(comic.page_images_in_order)
        except Exception as e:  # noqa: BLE001
            # The page list is unreadable rather than incomplete, so there are no pages to
            # sweep and this is the only thing there is to say about the title.
            return [str(e)]

        messages = []
        for page in required_pages:
            try:
                get_full_srce_filepath(comic, page)
            except Exception as e:  # noqa: BLE001
                messages.append(str(e))

        return messages

    def check_out_of_date_files(self, comic: ComicBook) -> int:
        """Check one comic's built files exist and are newer than what they were built from.

        Args:
            comic: The comic to check.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        title = get_safe_title(comic.get_comic_title())
        logger.info(f'Checking title "{title}".')

        out_of_date_errors = self.make_out_of_date_errors(title)

        self.check_srce_and_dest_files(comic, out_of_date_errors)
        self.check_zip_files(comic, out_of_date_errors)
        self.check_additional_files(comic, out_of_date_errors)

        self.print_check_errors(out_of_date_errors)

        ret_code = 1 if out_of_date_errors.is_error else 0

        if ret_code == 0:
            logger.info(f'There are no out of date problems with "{title}".')

        return ret_code

    def check_srce_and_dest_files(self, comic: ComicBook, errors: OutOfDateErrors) -> None:
        """Check each dest page against its source pages, and for dest pages nothing accounts for.

        A comic whose pages cannot be worked out at all is recorded as such and the rest
        of its checks are skipped.

        Args:
            comic: The comic to check.
            errors: Where the findings are recorded.

        """
        errors.current_upscale_recipe = (
            f'"{self._current_upscale_recipe.recipe_id}" ({self._current_upscale_recipe.upscaler})'
        )

        inset_file = comic.intro_inset_file
        if comic.get_title_enum() not in TITLES_WITHOUT_INSETS and not inset_file.is_file():
            errors.exception_errors.append(f'Inset file not found: "{inset_file}"')
            errors.checks_skipped = True
            return

        # Swept a page at a time before the list is built, because the build gives up on
        # the first page it cannot resolve: a title missing several restored pages used to
        # report one of them and stay silent about the rest.
        unresolvable = self.get_unresolvable_srce_file_errors(comic)
        if unresolvable:
            errors.exception_errors.extend(unresolvable)
            errors.checks_skipped = True
            return

        try:
            srce_and_dest_pages = get_sorted_srce_and_dest_pages(comic, get_full_paths=True)
        except Exception as e:  # noqa: BLE001
            errors.exception_errors.append(str(e))
            errors.checks_skipped = True
            return

        self.check_missing_or_out_of_date_dest_files(
            comic,
            srce_and_dest_pages,
            errors,
            check_image_size=self._check_panel_segment_image_size,
            current_upscale_recipe_id=self._current_upscale_recipe.recipe_id,
            home_chains=self._get_home_chains(comic),
        )
        self.check_unexpected_dest_image_files(comic, srce_and_dest_pages, errors)

    def _get_home_chains(self, comic: ComicBook) -> dict[str, HomeChain]:
        """Return each staged page's home chain, keyed by its page in `comic`.

        Only "All One-Pagers" has any. "All Covers" stages its members too, but a cover
        is never restored, so it has no chain below the scan to lose.
        """
        if comic.get_title_enum() != Titles.ALL_ONE_PAGERS:
            return {}

        return {
            collection_page: get_home_chain(self.comics_database, volume, page)
            for collection_page, (volume, page) in get_one_pager_home_pages().items()
        }

    @staticmethod
    def check_missing_or_out_of_date_dest_files(  # noqa: PLR0913
        comic: ComicBook,
        srce_and_dest_pages: SrceAndDestPages,
        errors: OutOfDateErrors,
        *,
        check_image_size: bool = False,
        current_upscale_recipe_id: str = "",
        home_chains: Mapping[str, HomeChain] | None = None,
    ) -> None:
        """Grade each dest page, and each stage of the chain behind it, against its inputs.

        Args:
            comic: The comic to check.
            srce_and_dest_pages: The source pages and the dest pages built from them, in step.
            errors: Where the findings are recorded.
            check_image_size: Also compare each panel segments file's page size with the
                restored image, which opens every restorable page.
            current_upscale_recipe_id: The recipe an upscayled page must have been made with.
            home_chains: For a collection, each staged page's restore chain in its home
                volume, keyed by page.

        """
        is_a_comic = comic.get_title_enum() not in NON_COMIC_TITLES
        # "Good Deeds" and "Silent Night" are built out of the fixes tree by design -
        # `get_final_srce_story_file` skips the restored tree for them - so their
        # dependency chain never holds a restored-tree file and the check below has
        # nothing to say about them. Not because the restored tree is empty for these
        # titles: pipeline output is sitting there, it is simply read by nobody.
        needs_restored_file = comic.get_title_str() not in HAND_RESTORED_TITLES
        restored_image_dir = comic.get_srce_restored_image_dir()
        upscayled_image_dir = comic.get_srce_upscayled_image_dir()

        for srce_page, dest_page in zip(
            srce_and_dest_pages.srce_pages, srce_and_dest_pages.dest_pages, strict=True
        ):
            dest_file = Path(dest_page.page_filename)
            if not dest_file.is_file():
                errors.srce_and_dest_files_missing.append(
                    (Path(srce_page.page_filename), dest_file),
                )
                continue

            dependencies = dating_dependencies(
                get_restored_srce_dependencies(comic, srce_page), comic.ini_file
            )

            if srce_page.page_type in RESTORABLE_PAGE_TYPES:
                if needs_restored_file and not has_restored_file_in_chain(
                    dependencies, restored_image_dir
                ):
                    errors.pages_built_without_restored_file.append(
                        (Path(srce_page.page_filename), dest_file),
                    )

                # A hand-restored page's upscale feeds nothing - the restore skips it - so
                # what it was made with does not matter. Not on disk is the chain's finding.
                upscayled_file = get_upscayled_file_in_chain(dependencies, upscayled_image_dir)
                if (
                    current_upscale_recipe_id
                    and upscayled_file is not None
                    and upscayled_file.is_file()
                    and not comic.is_hand_restored(get_page_str(srce_page.page_num))
                ):
                    stale = get_stale_upscale(upscayled_file, current_upscale_recipe_id)
                    if stale is not None:
                        errors.stale_upscayled_files.append(stale)

                # Only while the page is staged: one the collection restored for itself is
                # a real file here, and its home volume has nothing to grade.
                home_chain = (home_chains or {}).get(get_page_str(srce_page.page_num))
                if home_chain is not None and Path(srce_page.page_filename).is_symlink():
                    check_home_chain(home_chain, errors, current_upscale_recipe_id)

                segments_file = comic.get_srce_panel_segments_file(get_page_str(srce_page.page_num))
                errors.stale_panel_segments.extend(
                    (override_file, segments_file)
                    for override_file in get_newer_panel_overrides(
                        comic, srce_page.page_num, segments_file
                    )
                )

                faults = check_panel_segments_file(
                    segments_file,
                    has_overall_bounds_override=(
                        comic.get_final_fixes_overall_panel_bounds_file(srce_page.page_num)
                        is not None
                    ),
                    panel_order_file=comic.get_final_fixes_panel_order_file(srce_page.page_num),
                    restored_image=Path(srce_page.page_filename) if check_image_size else None,
                )
                if faults:
                    errors.invalid_panel_segments.append(
                        (
                            segments_file,
                            faults,
                            staged_page_source(segments_file, Path(srce_page.page_filename)),
                        )
                    )

            dest_timestamp = get_timestamp(dest_file)
            chain = walk_srce_dependency_chain(
                dependencies,
                dest_file,
                dest_timestamp,
                errors.max_srce,
                is_a_comic=is_a_comic,
            )

            errors.srce_and_dest_files_out_of_date.extend(chain.stale_pairs)
            errors.max_srce = chain.max_srce
            errors.max_dest = fold_max(errors.max_dest, dest_file, dest_timestamp)

    @staticmethod
    def check_unexpected_dest_image_files(
        comic: ComicBook,
        srce_and_dest_pages: SrceAndDestPages,
        errors: OutOfDateErrors,
    ) -> None:
        """Record the files in the dest image dir that are not one of the comic's pages.

        Args:
            comic: The comic to check.
            srce_and_dest_pages: The comic's pages.
            errors: Where the findings are recorded.

        """
        dest_image_dir = comic.get_dest_image_dir()
        unexpected = unexpected_entries(
            dest_image_dir, (Path(page.page_filename) for page in srce_and_dest_pages.dest_pages)
        )

        if unexpected is None:
            errors.dest_dir_files_missing.append(dest_image_dir)
            return

        errors.unexpected_dest_image_files.extend(unexpected)

    def _check_dest_dir_info_files(self, dest_dirs_info_list: list[tuple[Path, Path]]) -> int:
        """Check each built comic's directory holds only its images, ini and info files.

        Args:
            dest_dirs_info_list: Each title's `(ini file, dest dir)`.

        Returns:
            0 if every dest directory holds only what it should, 1 otherwise.

        """
        ret_code = 0

        for ini_file, dest_dir in dest_dirs_info_list:
            allowed = {dest_dir / IMAGES_SUBDIR, dest_dir / ini_file.name} | {
                dest_dir / name for name in DEST_NON_IMAGE_FILES
            }
            unexpected = unexpected_entries(dest_dir, allowed)

            if unexpected is None:
                print(f'{ERROR_MSG_PREFIX}The dest directory "{dest_dir}" is missing.')
                ret_code = 1
                continue

            for file in unexpected:
                print(f'{ERROR_MSG_PREFIX}The info file "{file}" was unexpected.')
                ret_code = 1

        return ret_code

    def check_unexpected_files(  # noqa: PLR0913
        self,
        srce_dirs_list: list[Path],
        dest_dirs_info_list: list[tuple[Path, Path]],
        allowed_zip_files: list[Path],
        allowed_zip_series_symlink_dirs: set[Path],
        allowed_zip_series_symlinks: list[Path],
        allowed_zip_year_symlink_dirs: set[Path],
        allowed_zip_year_symlinks: list[Path],
    ) -> int:
        """Sweep each directory of the comics tree for entries no title accounts for.

        Args:
            srce_dirs_list: What belongs in the library's root directory.
            dest_dirs_info_list: Each title's `(ini file, dest dir)`.
            allowed_zip_files: Every title's comic zip.
            allowed_zip_series_symlink_dirs: The series directories.
            allowed_zip_series_symlinks: Every title's series symlink.
            allowed_zip_year_symlink_dirs: The year directories.
            allowed_zip_year_symlinks: Every title's year symlink.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        allowed_main_dir_files = [
            THE_CHRONOLOGICAL_DIRS_DIR,
            THE_CHRONOLOGICAL_DIR,
            THE_YEARS_COMICS_DIR,
            *allowed_zip_series_symlink_dirs,
        ]

        # Each namespace to sweep, as (what to call it, where, what belongs there).
        sweeps: list[tuple[str, Path, Iterable[Path]]] = [
            ("main", BARKS_ROOT_DIR, srce_dirs_list),
            ("main", THE_COMICS_DIR, allowed_main_dir_files),
        ]

        if dest_dirs_info_list:
            allowed_dest_dirs = [dest_dir for _ini_file, dest_dir in dest_dirs_info_list]
            sweeps.append(("dest", allowed_dest_dirs[0].parent, allowed_dest_dirs))

        if allowed_zip_files:
            sweeps.append(("zip", allowed_zip_files[0].parent, allowed_zip_files))

        # Sorted: these dirs come from a set, so the report would otherwise jump between
        # series - and between years - at random.
        if allowed_zip_series_symlinks:
            sweeps.extend(
                ("series", symlink_dir, allowed_zip_series_symlinks)
                for symlink_dir in sorted(allowed_zip_series_symlink_dirs)
            )

        if allowed_zip_year_symlinks:
            year_parent_dir = next(iter(allowed_zip_year_symlink_dirs)).parent
            sweeps.append(("year dir", year_parent_dir, allowed_zip_year_symlink_dirs))
            sweeps.extend(
                ("year", symlink_dir, allowed_zip_year_symlinks)
                for symlink_dir in sorted(allowed_zip_year_symlink_dirs)
            )

        ret_code = self._check_dest_dir_info_files(dest_dirs_info_list)

        for label, directory, allowed in sweeps:
            if self.check_files_in_dir(label, directory, allowed) != 0:
                ret_code = 1

        if ret_code != 0:
            print()

        return ret_code

    @staticmethod
    def check_files_in_dir(file_type: str, dir_path: Path, allowed_files: Iterable[Path]) -> int:
        """Report a directory that is missing, or the entries in it that do not belong.

        Args:
            file_type: What to call the directory's entries in a finding.
            dir_path: The directory to sweep.
            allowed_files: The entries that belong there.

        Returns:
            0 if nothing was found, 1 otherwise.

        """
        unexpected = unexpected_entries(dir_path, allowed_files)

        if unexpected is None:
            print(f'{ERROR_MSG_PREFIX}The directory "{dir_path}" is missing.')
            return 1

        for file in unexpected:
            print(f'{ERROR_MSG_PREFIX}The {file_type} directory file "{file}" was unexpected.')

        return 1 if unexpected else 0

    def check_zip_files(self, comic: ComicBook, errors: OutOfDateErrors) -> None:
        """Grade the comic's zip, and unless turned off its two symlinks, for freshness.

        Args:
            comic: The comic to check.
            errors: Where the verdicts are recorded.

        """
        errors.zip_errors = check_zip_freshness(
            comic.get_dest_comic_zip(), errors.max_srce, errors.max_dest
        )

        if not self._check_symlinks:
            logger.info("Check symlinks flag turned off. Not checking.")
            return

        # Both symlinks are graded, even when the first is missing. This used to `return`
        # at the first missing one, so a missing series symlink hid the year symlink's
        # state entirely and two runs were needed to see both faults.
        errors.series_zip_symlink_errors = check_zip_symlink_freshness(
            comic.get_dest_series_comic_zip_symlink(), errors.zip_errors, errors.max_dest
        )
        errors.year_zip_symlink_errors = check_zip_symlink_freshness(
            comic.get_dest_year_comic_zip_symlink(), errors.zip_errors, errors.max_dest
        )

    @staticmethod
    def check_additional_files(comic: ComicBook, errors: OutOfDateErrors) -> None:
        """Check the dest dir's info files are all there and newer than the newest source.

        Args:
            comic: The comic to check.
            errors: Where the findings are recorded.

        """
        dest_dir = comic.get_dest_dir()
        if not dest_dir.is_dir():
            errors.dest_dir_files_missing.append(dest_dir)
            return

        errors.expected_chronological_number = comic.chronological_number
        errors.stale_chronological_numbers = stale_chronological_numbers(
            dest_dir, comic.chronological_number
        )

        # Sorted: `DEST_NON_IMAGE_FILES` is a set, so the findings would otherwise come
        # out in a different order on every run.
        for file in sorted(DEST_NON_IMAGE_FILES):
            file_path = dest_dir / file
            if not file_path.is_file():
                errors.dest_dir_files_missing.append(file_path)
                continue
            if is_stale(get_timestamp(file_path), errors.max_srce):
                errors.dest_dir_files_out_of_date.append(file_path)

    def print_check_errors(self, errors: OutOfDateErrors) -> None:
        """Print everything recorded against one title.

        Args:
            errors: The title's findings.

        """
        if errors.file_findings:
            self.print_out_of_date_or_missing_errors(errors)

        if errors.zip_errors.missing:
            print(
                f'{ERROR_MSG_PREFIX}For "{errors.title}",'
                f' the zip file "{errors.zip_errors.file}" is missing.',
            )

        if errors.series_zip_symlink_errors.missing:
            print(
                f'{ERROR_MSG_PREFIX}For "{errors.title}",'
                f' the series symlink "{errors.series_zip_symlink_errors.symlink}" is missing.',
            )

        if errors.year_zip_symlink_errors.missing:
            print(
                f'{ERROR_MSG_PREFIX}For "{errors.title}",'
                f' the year symlink "{errors.year_zip_symlink_errors.symlink}" is missing.',
            )

        zip_errors = errors.zip_errors
        if zip_errors.out_of_date_wrt_srce and errors.max_srce is not None:
            print(
                _stale_artifact_msg(
                    errors.title,
                    "zip file",
                    zip_errors.file,
                    f'the srce file "{errors.max_srce.file}"',
                    zip_errors.timestamp,
                    errors.max_srce.timestamp,
                )
            )

        if zip_errors.out_of_date_wrt_dest and errors.max_dest is not None:
            print(
                _stale_artifact_msg(
                    errors.title,
                    "zip file",
                    zip_errors.file,
                    _MAX_DEST_REFERENCE,
                    zip_errors.timestamp,
                    errors.max_dest.timestamp,
                )
            )

        self.print_symlink_findings(errors, "series", errors.series_zip_symlink_errors)
        self.print_symlink_findings(errors, "year", errors.year_zip_symlink_errors)

        if len(errors.unexpected_dest_image_files) > 0:
            print()
            self.print_unexpected_dest_image_files_errors(errors)

        self.print_stale_chronological_number_warnings(errors)

    @staticmethod
    def print_stale_chronological_number_warnings(errors: OutOfDateErrors) -> None:
        """Warn about info files that recorded a chronological number other than the current one.

        Args:
            errors: The title's findings.

        """
        if not errors.stale_chronological_numbers:
            return

        print(
            f'{WARNING_MSG_PREFIX}For "{errors.title}", the chronological number is'
            f" {errors.expected_chronological_number}, but the build recorded another:"
        )
        for file, num in errors.stale_chronological_numbers:
            print(f'{BLANK_WARN_MSG_PREFIX}"{get_relpath(file)}" records {num}.')
        print(
            f"{BLANK_WARN_MSG_PREFIX}Renamed onto its new number but not rebuilt; harmless,"
            f" and a rebuild clears it."
        )

    @staticmethod
    def print_symlink_findings(
        errors: OutOfDateErrors,
        which: str,
        symlink_errors: ZipSymlinkOutOfDateErrors,
    ) -> None:
        """Report one zip symlink's staleness findings.

        Args:
            errors: The title's findings, for the title name and the dest maximum.
            which: "series" or "year", naming the symlink in the message.
            symlink_errors: That symlink's verdict.

        """
        if symlink_errors.out_of_date_wrt_zip:
            print(
                _stale_artifact_msg(
                    errors.title,
                    f"{which} symlink",
                    symlink_errors.symlink,
                    f'the zip file\n{BLANK_ERR_MSG_PREFIX}"{errors.zip_errors.file}":',
                    symlink_errors.timestamp,
                    errors.zip_errors.timestamp,
                )
            )

        if symlink_errors.out_of_date_wrt_dest and errors.max_dest is not None:
            print(
                _stale_artifact_msg(
                    errors.title,
                    f"{which} symlink",
                    symlink_errors.symlink,
                    _MAX_DEST_REFERENCE,
                    symlink_errors.timestamp,
                    errors.max_dest.timestamp,
                )
            )

    @staticmethod
    def print_unexpected_dest_image_files_errors(errors: OutOfDateErrors) -> None:
        """Print each dest image file that no page accounts for.

        Args:
            errors: The title's findings.

        """
        for file in errors.unexpected_dest_image_files:
            print(f'{ERROR_MSG_PREFIX}The dest image file "{get_relpath(file)}" was unexpected.')

    @staticmethod
    def _print_dest_dir_findings(errors: OutOfDateErrors) -> None:
        """Report the title's info files: the missing ones, then the stale ones."""
        if errors.dest_dir_files_missing:
            for missing_file in errors.dest_dir_files_missing:
                print(f'{ERROR_MSG_PREFIX}The dest file "{missing_file}" is missing.')
            print()

        # `max_srce` is what makes a dest dir file out of date, so it is always set when
        # the list is non-empty. Narrowed rather than asserted: this used to be a bare
        # `assert` over an invariant held by two fields assigned 380 lines apart.
        if errors.dest_dir_files_out_of_date and errors.max_srce is not None:
            for out_of_date_file in errors.dest_dir_files_out_of_date:
                print(
                    get_file_out_of_date_wrt_max_timestamp_msg(
                        out_of_date_file,
                        errors.max_srce,
                        ERROR_MSG_PREFIX,
                    ),
                )
            print()

        if errors.exception_errors:
            for err_msg in errors.exception_errors:
                print(f'{ERROR_MSG_PREFIX}For "{errors.title}", there was an error: {err_msg}.')
            if errors.checks_skipped:
                # Without this the errors above read as the whole of what is wrong with the
                # title, when in fact they are the reason nothing else about it was looked at.
                print(
                    f'{ERROR_MSG_PREFIX}For "{errors.title}", the page and dest dir checks'
                    f" were skipped: the above had to be fixed first."
                )
            print()

    @staticmethod
    def _print_page_tally(errors: OutOfDateErrors) -> None:
        """Report one tally line naming whichever kinds of page finding occurred."""
        counted = [
            f"{len(findings)} {noun}"
            for findings, noun in (
                (errors.srce_and_dest_files_missing, "missing dest files"),
                (errors.srce_and_dest_files_out_of_date, "out of date dest files"),
                (
                    errors.pages_built_without_restored_file,
                    "restorable pages built from outside the restored tree",
                ),
                (errors.stale_panel_segments, "stale panel segments"),
                (errors.invalid_panel_segments, "invalid panel segments files"),
                (errors.stale_upscayled_files, "upscayled pages not at the current recipe"),
            )
            if findings
        ]

        if counted:
            print(
                f'{ERROR_MSG_PREFIX}For "{errors.title}", there were {" and ".join(counted)}.\n',
            )

    @staticmethod
    def _print_stale_upscale_findings(errors: OutOfDateErrors) -> None:
        """Report a title's off-recipe upscayled pages, grouped by what made them.

        Grouped rather than listed: changing an upscale setting puts every page in the
        library here at once, and five thousand lines would bury every other finding. The
        pages themselves go to the debug log.
        """
        if not errors.stale_upscayled_files:
            return

        print(
            f'{ERROR_MSG_PREFIX}For "{errors.title}", {len(errors.stale_upscayled_files)}'
            f" upscayled page(s) were not made with the current upscale recipe"
            f" {errors.current_upscale_recipe}:"
        )

        made_with = Counter(
            (stale.upscaler, stale.recipe_id) for stale in errors.stale_upscayled_files
        )
        for (upscaler, recipe_id), count in sorted(made_with.items()):
            made_by = upscaler or "an unrecorded upscaler"
            recipe = f'recipe "{recipe_id}"' if recipe_id else "no recipe recorded"
            print(f"{BLANK_ERR_MSG_PREFIX}{count} made by {made_by}, {recipe}.")

        print(
            f"{BLANK_ERR_MSG_PREFIX}Re-run barks-batch-upscayl for them; barks-upscale-status"
            f" shows what is left."
        )

        for stale in errors.stale_upscayled_files:
            logger.debug(
                f'Off-recipe upscayled page "{stale.file}":'
                f' upscaler "{stale.upscaler}", recipe "{stale.recipe_id}".'
            )

    @staticmethod
    def print_out_of_date_or_missing_errors(errors: OutOfDateErrors) -> None:
        """Print the missing and out-of-date file findings.

        Args:
            errors: The title's findings.

        """
        for srce_file, dest_file in errors.srce_and_dest_files_missing:
            print(
                f'{ERROR_MSG_PREFIX}There is no dest file "{dest_file}"'
                f' matching srce file "{srce_file}".',
            )
        for srce_file, dest_file in errors.srce_and_dest_files_out_of_date:
            print(get_file_out_of_date_with_other_file_msg(dest_file, srce_file, ERROR_MSG_PREFIX))
        for srce_file, dest_file in errors.pages_built_without_restored_file:
            print(
                f'{ERROR_MSG_PREFIX}The dest file "{get_relpath(dest_file)}"\n'
                f"{BLANK_ERR_MSG_PREFIX}is a restorable page built from a file outside the"
                f" restored tree:\n"
                f'{BLANK_ERR_MSG_PREFIX}"{get_relpath(srce_file)}".\n'
                f"{BLANK_ERR_MSG_PREFIX}Restore that page, then rebuild.",
            )
        for override_file, segments_file in errors.stale_panel_segments:
            print(
                get_file_out_of_date_with_other_file_msg(
                    segments_file,
                    override_file,
                    ERROR_MSG_PREFIX,
                ),
            )
            print(
                f"{BLANK_ERR_MSG_PREFIX}The hand-made panel override was edited after the"
                f" panel segments were computed from it.\n"
                f"{BLANK_ERR_MSG_PREFIX}Re-run barks-batch-panel-bounds for that page.",
            )
        for segments_file, faults, staged_from in errors.invalid_panel_segments:
            print(
                f'{ERROR_MSG_PREFIX}The panel segments file "{get_relpath(segments_file)}"'
                f" is invalid:"
            )
            for fault in faults:
                print(f"{BLANK_ERR_MSG_PREFIX}- {fault}")
            if staged_from is None:
                print(
                    f'{BLANK_ERR_MSG_PREFIX}Fix the page\'s "bounded" override (a "NNN.jpg" or a'
                    f' "NNN-outlines.json", or a "NNN-panel-order.json" for the order) and re-run'
                    f" barks-batch-panel-bounds.\n"
                    f"{BLANK_ERR_MSG_PREFIX}A one-pager's goes in its own volume, under its own"
                    f" page number.",
                )
            else:
                # Instead of the advice above, not beside it: an override is read from
                # the page's own volume, and `barks-batch-panel-bounds` skips a linked page.
                print(
                    f"{BLANK_ERR_MSG_PREFIX}This page is staged from another volume:\n"
                    f'{BLANK_ERR_MSG_PREFIX}"{get_relpath(staged_from)}".\n'
                    f'{BLANK_ERR_MSG_PREFIX}Fix that page\'s "bounded" override there and'
                    f" re-run barks-batch-panel-bounds for that volume.",
                )

        ComicsIntegrityChecker._print_stale_upscale_findings(errors)

        if errors.file_findings:
            print()

        ComicsIntegrityChecker._print_dest_dir_findings(errors)
        ComicsIntegrityChecker._print_page_tally(errors)
