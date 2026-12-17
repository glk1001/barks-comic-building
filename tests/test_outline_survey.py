"""Listing the pages whose panels are not their boxes: measuring, grouping, the files."""

# ruff: noqa: PLR2004

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from barks_comic_building.restore import outline_survey as survey_module
from barks_comic_building.restore.outline_survey import (
    BOX_A_LITTLE_OFF,
    BOX_WRONG,
    BY_VOLUME_LIST_FILE,
    CAPTION_HEIGHT,
    GROUPS,
    LEFT_OUT_HAS_OUTLINES,
    LEFT_OUT_LINKED,
    LEFT_OUT_NO_FILES,
    LEFT_OUT_NOTHING_TO_DO,
    LIST_COLUMNS,
    MAX_CLEAN_CORNERS,
    NO_FILE,
    RANKED_LIST_FILE,
    SHEET_COLS,
    THUMB_SIZE,
    ListedPage,
    PageJob,
    PageMeasure,
    add_no_pages,
    draw_page_tile,
    get_group,
    make_sheet,
    measure_page,
    rank_pages,
    read_list,
    read_no_pages,
    survey_page,
    take_off_lists,
    write_lists,
)

PAGE_SIZE = (400, 600)
# Two panels side by side with a slanted gutter between them, and the boxes round them.
LEFT_OF_SLANT = [(20, 20), (200, 20), (150, 280), (20, 280)]
RIGHT_OF_SLANT = [(220, 20), (380, 20), (380, 280), (170, 280)]
SLANT_BOXES = [[20, 20, 181, 261], [170, 20, 211, 261]]
# An L-shaped panel across the top and down the right, and a panel in its corner.
L_SHAPE = [(20, 20), (380, 20), (380, 280), (220, 280), (220, 140), (20, 140)]
IN_THE_CORNER = [(20, 160), (200, 160), (200, 280), (20, 280)]
L_BOXES = [[20, 20, 361, 261], [20, 160, 181, 121]]
# Two plain rectangles.
TOP = [(20, 20), (380, 20), (380, 280), (20, 280)]
BOTTOM = [(20, 300), (380, 300), (380, 560), (20, 560)]
PLAIN_BOXES = [[20, 20, 361, 261], [20, 300, 361, 261]]


class TestMeasurePage:
    def test_rectangles_the_trace_agrees_with_are_not_wrong(self) -> None:
        measure = measure_page(PLAIN_BOXES, [TOP, BOTTOM])

        assert measure.is_paired
        assert (measure.panels, measure.traced) == (2, 2)
        assert measure.worst < BOX_A_LITTLE_OFF
        assert measure.min_fill == pytest.approx(1.0)
        assert measure.most_corners == 4

    def test_a_slanted_gutter_makes_both_boxes_wrong(self) -> None:
        measure = measure_page(SLANT_BOXES, [LEFT_OF_SLANT, RIGHT_OF_SLANT])

        assert measure.is_paired
        assert measure.worst >= BOX_WRONG
        assert measure.worst_panel in (1, 2)
        assert measure.min_fill < 0.95

    def test_the_worst_box_is_the_one_holding_another_panel(self) -> None:
        measure = measure_page(L_BOXES, [L_SHAPE, IN_THE_CORNER])

        # The L's box is the whole top of the page, and a third of it is the other panel.
        assert measure.worst_panel == 1
        assert measure.worst == pytest.approx(0.30, abs=0.03)
        assert measure.most_corners == 6

    def test_the_trace_is_paired_with_the_boxes_whatever_order_it_is_in(self) -> None:
        measure = measure_page(L_BOXES, [IN_THE_CORNER, L_SHAPE])

        assert measure.worst_panel == 1

    def test_a_trace_with_another_number_of_panels_is_not_paired(self) -> None:
        measure = measure_page(PLAIN_BOXES, [TOP])

        assert not measure.is_paired
        assert (measure.panels, measure.traced) == (2, 1)
        assert measure.worst == 0.0

    def test_a_traced_panel_that_is_none_of_the_boxes_is_not_paired(self) -> None:
        measure = measure_page(PLAIN_BOXES, [TOP, [(20, 570), (380, 570), (380, 590), (20, 590)]])

        assert not measure.is_paired


def _measure(
    *, worst: float = 0.0, min_fill: float = 1.0, most_corners: int = 4, is_paired: bool = True
) -> PageMeasure:
    return PageMeasure(
        8,
        8,
        is_paired=is_paired,
        worst=worst,
        worst_panel=1,
        min_fill=min_fill,
        most_corners=most_corners,
    )


class TestGetGroup:
    def test_rectangles_need_nothing(self) -> None:
        assert get_group(_measure(), labelled_irregular=False) is None
        assert get_group(_measure(), labelled_irregular=True) is None

    def test_a_loose_box_round_a_rectangle_needs_nothing(self) -> None:
        # The box is off, but the panel is a rectangle: outlines would not say more.
        assert get_group(_measure(worst=0.2, min_fill=0.99), labelled_irregular=True) is None

    def test_a_clean_trace_goes_by_how_wrong_the_worst_box_is(self) -> None:
        assert get_group(_measure(worst=0.30, min_fill=0.7), labelled_irregular=False) == "A"
        assert get_group(_measure(worst=0.05, min_fill=0.9), labelled_irregular=False) == "B"
        assert get_group(_measure(worst=0.01, min_fill=0.9), labelled_irregular=False) is None

    def test_a_clean_trace_is_ready_whether_or_not_the_page_is_labelled(self) -> None:
        measure = _measure(worst=0.30, min_fill=0.7)

        assert get_group(measure, labelled_irregular=True) == "A"

    def test_many_corners_need_a_look_and_the_label_says_how_likely(self) -> None:
        measure = _measure(worst=0.30, min_fill=0.7, most_corners=MAX_CLEAN_CORNERS + 1)

        assert get_group(measure, labelled_irregular=True) == "C"
        assert get_group(measure, labelled_irregular=False) == "F"

    def test_other_panels_than_the_segments_need_a_look(self) -> None:
        assert get_group(_measure(is_paired=False), labelled_irregular=True) == "D"
        assert get_group(_measure(is_paired=False), labelled_irregular=False) == "E"

    def test_every_group_is_described(self) -> None:
        assert set(GROUPS) == set("ABCDEF")


def _draw(file: Path, panels: list[list[tuple[int, int]]]) -> None:
    image = Image.new("RGB", PAGE_SIZE, "white")
    draw = ImageDraw.Draw(image)
    for panel in panels:
        draw.polygon(panel, fill=(170, 210, 230), outline="black", width=3)
    file.parent.mkdir(parents=True, exist_ok=True)
    image.save(file)


def _job(
    tmp_path: Path, panels: list[list[tuple[int, int]]], segments: Mapping[str, object]
) -> PageJob:
    srce_file = tmp_path / "restored" / "062.png"
    _draw(srce_file, panels)
    segments_file = tmp_path / "segments" / "062.json"
    segments_file.parent.mkdir()
    segments_file.write_text(json.dumps(segments))
    return PageJob(22, "062", "A Title", srce_file, segments_file, tmp_path / "tags" / "062.json")


class TestSurveyPage:
    def test_an_l_shaped_panel_puts_its_page_on_the_list(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [L_SHAPE, IN_THE_CORNER], {"size": [400, 600], "panels": L_BOXES})

        surveyed = survey_page(job)

        assert surveyed.listed is not None
        assert surveyed.listed.group == "A"
        assert surveyed.listed.measure.worst_panel == 1
        assert surveyed.listed.labelled_irregular == ""

    def test_nothing_is_written_to_the_page(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [L_SHAPE, IN_THE_CORNER], {"size": [400, 600], "panels": L_BOXES})
        before = {file: file.read_bytes() for file in tmp_path.rglob("*") if file.is_file()}

        survey_page(job)

        assert {file: file.read_bytes() for file in tmp_path.rglob("*") if file.is_file()} == before

    def test_a_page_of_rectangles_is_left_off(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [TOP, BOTTOM], {"size": [400, 600], "panels": PLAIN_BOXES})

        surveyed = survey_page(job)

        assert surveyed.listed is None
        assert surveyed.left_out == LEFT_OUT_NOTHING_TO_DO

    def test_a_page_that_has_outlines_is_left_off(self, tmp_path: Path) -> None:
        segments = {
            "size": [400, 600],
            "panels": L_BOXES,
            "outlines": [[list(point) for point in L_SHAPE], [list(p) for p in IN_THE_CORNER]],
        }
        job = _job(tmp_path, [L_SHAPE, IN_THE_CORNER], segments)

        assert survey_page(job).left_out == LEFT_OUT_HAS_OUTLINES

    def test_the_irregular_label_is_read_from_the_panel_tags(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [L_SHAPE], {"size": [400, 600], "panels": PLAIN_BOXES})
        job.tags_file.parent.mkdir()
        job.tags_file.write_text(
            json.dumps({"page": {"irregular_panels": {"label": "yes", "frameless": 0.3}}})
        )

        surveyed = survey_page(job)

        # One panel traced where the segments hold two, on a page labelled irregular.
        assert surveyed.listed is not None
        assert surveyed.listed.group == "D"
        assert surveyed.listed.labelled_irregular == "yes"
        assert surveyed.listed.is_borderless

    def test_a_page_with_no_segments_is_left_off(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [TOP], {"size": [400, 600], "panels": PLAIN_BOXES})
        job.segments_file.unlink()

        assert survey_page(job).left_out == LEFT_OUT_NO_FILES

    def test_a_page_linked_from_another_volume_is_left_off(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [TOP], {"size": [400, 600], "panels": PLAIN_BOXES})
        linked = tmp_path / "linked.png"
        linked.symlink_to(job.srce_file)
        linked_job = PageJob(22, "062", "A Title", linked, job.segments_file, job.tags_file)

        assert survey_page(linked_job).left_out == LEFT_OUT_LINKED


def _listed(volume: int, page_str: str, group: str, worst: float) -> ListedPage:
    job = PageJob(volume, page_str, "A Title", Path("p.png"), Path("s.json"), Path("t.json"))
    return ListedPage(job, group, _measure(worst=worst, min_fill=0.7), "yes", is_borderless=False)


class TestTheLists:
    PAGES = (
        _listed(9, "072", "A", 0.48),
        _listed(4, "065", "B", 0.05),
        _listed(24, "008", "A", 0.42),
        _listed(4, "012", "A", 0.42),
    )

    def test_the_worst_box_of_the_first_group_comes_first(self) -> None:
        ranked = rank_pages(self.PAGES)

        assert [page.job.key for page in ranked] == [
            (9, "072"),
            (4, "012"),
            (24, "008"),
            (4, "065"),
        ]

    def test_both_files_hold_the_same_rows_in_their_own_order(self, tmp_path: Path) -> None:
        ranked_file, by_volume_file = tmp_path / "ranked.tsv", tmp_path / "by-volume.tsv"

        count = write_lists(self.PAGES, ranked_file, by_volume_file)

        ranked, by_volume = read_list(ranked_file), read_list(by_volume_file)
        assert count == 4
        assert [row["rank"] for row in ranked] == ["1", "2", "3", "4"]
        assert [(row["volume"], row["page"]) for row in by_volume] == [
            ("4", "012"),
            ("4", "065"),
            ("9", "072"),
            ("24", "008"),
        ]
        assert sorted(ranked, key=lambda row: row["rank"]) == sorted(
            by_volume, key=lambda row: row["rank"]
        )

    def test_a_row_says_what_its_group_means(self, tmp_path: Path) -> None:
        write_lists(self.PAGES, tmp_path / "ranked.tsv", tmp_path / "by-volume.tsv")

        first = read_list(tmp_path / "ranked.tsv")[0]

        assert tuple(first) == LIST_COLUMNS
        assert first["worst_pct"] == "48"
        assert first["what"] == GROUPS["A"]

    def test_a_page_whose_panels_were_not_paired_has_no_worst_box(self, tmp_path: Path) -> None:
        job = PageJob(1, "080", "A Title", Path("p.png"), Path("s.json"), Path("t.json"))
        page = ListedPage(job, "D", PageMeasure(5, 4, is_paired=False), "yes", is_borderless=False)

        write_lists([page], tmp_path / "ranked.tsv", tmp_path / "by-volume.tsv")

        row = read_list(tmp_path / "ranked.tsv")[0]
        assert (row["panels"], row["traced"]) == ("5", "4")
        assert (row["worst_pct"], row["worst_panel"]) == ("", "")


class TestTakingPagesOffTheLists:
    def test_a_page_goes_from_both_files_and_the_rest_keep_their_ranks(
        self, tmp_path: Path
    ) -> None:
        ranked_file, by_volume_file = tmp_path / "ranked.tsv", tmp_path / "by-volume.tsv"
        write_lists(TestTheLists.PAGES, ranked_file, by_volume_file)

        left = take_off_lists(ranked_file, by_volume_file, [(4, "012")])

        assert left == 3
        assert [(row["rank"], row["page"]) for row in read_list(ranked_file)] == [
            ("1", "072"),
            ("3", "008"),
            ("4", "065"),
        ]
        assert [(row["volume"], row["page"]) for row in read_list(by_volume_file)] == [
            ("4", "065"),
            ("9", "072"),
            ("24", "008"),
        ]

    def test_a_page_that_is_not_listed_changes_nothing(self, tmp_path: Path) -> None:
        ranked_file, by_volume_file = tmp_path / "ranked.tsv", tmp_path / "by-volume.tsv"
        write_lists(TestTheLists.PAGES, ranked_file, by_volume_file)
        before = ranked_file.read_text(), by_volume_file.read_text()

        assert take_off_lists(ranked_file, by_volume_file, [(7, "017")]) == 4
        assert (ranked_file.read_text(), by_volume_file.read_text()) == before


class TestTheNoFile:
    def test_no_file_is_no_pages(self, tmp_path: Path) -> None:
        assert read_no_pages(tmp_path / "no.tsv") == {}

    def test_pages_are_recorded_with_their_note(self, tmp_path: Path) -> None:
        no_file = tmp_path / "no.tsv"

        added = add_no_pages(no_file, 7, [17, 23], "borderless")

        assert added == ["017", "023"]
        assert read_no_pages(no_file) == {(7, "017"): "borderless", (7, "023"): "borderless"}

    def test_a_page_already_recorded_is_left_as_it_was(self, tmp_path: Path) -> None:
        no_file = tmp_path / "no.tsv"
        add_no_pages(no_file, 7, [17], "borderless")

        added = add_no_pages(no_file, 7, [17, 18, 18], "a trace gone wrong")

        assert added == ["018"]
        assert read_no_pages(no_file) == {
            (7, "017"): "borderless",
            (7, "018"): "a trace gone wrong",
        }

    def test_rows_stay_in_the_order_they_were_added(self, tmp_path: Path) -> None:
        no_file = tmp_path / "no.tsv"
        add_no_pages(no_file, 14, [8], "")
        add_no_pages(no_file, 7, [17], "")

        assert no_file.read_text().splitlines() == ["volume\tpage\tnote", "14\t008\t", "7\t017\t"]

    def test_the_same_page_number_in_another_volume_is_another_page(self, tmp_path: Path) -> None:
        no_file = tmp_path / "no.tsv"
        add_no_pages(no_file, 7, [17], "")

        assert add_no_pages(no_file, 8, [17], "") == ["017"]


class TestTheNoCommand:
    """`no` as it is typed: the pages are recorded and are off the lists at once."""

    @pytest.fixture
    def tags_root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setattr(survey_module, "ComicsDatabase", lambda: None)
        monkeypatch.setattr(survey_module, "get_tags_root", lambda _database: tmp_path)
        monkeypatch.setattr(survey_module, "init_logging", lambda *_args: None)
        write_lists(TestTheLists.PAGES, tmp_path / RANKED_LIST_FILE, tmp_path / BY_VOLUME_LIST_FILE)
        return tmp_path

    def test_pages_are_recorded_and_leave_both_lists(self, tags_root: Path) -> None:
        result = CliRunner().invoke(
            survey_module.app, ["no", "--volume", "4", "12", "65", "--note", "borderless"]
        )

        assert result.exit_code == 0, result.output
        assert read_no_pages(tags_root / NO_FILE) == {
            (4, "012"): "borderless",
            (4, "065"): "borderless",
        }
        assert [row["page"] for row in read_list(tags_root / RANKED_LIST_FILE)] == ["072", "008"]
        assert [row["page"] for row in read_list(tags_root / BY_VOLUME_LIST_FILE)] == [
            "072",
            "008",
        ]
        assert "2 are left on the list" in result.output
        assert "4/012  A Title, group A: recorded." in result.output

    def test_recording_a_page_twice_changes_nothing_the_second_time(self, tags_root: Path) -> None:
        runner = CliRunner()
        runner.invoke(survey_module.app, ["no", "--volume", "4", "12"])
        before = {file.name: file.read_text() for file in tags_root.iterdir()}

        result = runner.invoke(survey_module.app, ["no", "--volume", "4", "12"])

        assert result.exit_code == 0, result.output
        assert "4/012 is recorded already" in result.output
        assert {file.name: file.read_text() for file in tags_root.iterdir()} == before

    def test_a_page_that_is_not_on_the_list_is_refused(self, tags_root: Path) -> None:
        # 4/013 for 4/012: a slip of the finger must not put a page nobody looked at
        # out of every later list.
        result = CliRunner().invoke(survey_module.app, ["no", "--volume", "4", "13"])

        assert result.exit_code == 1
        assert "NOT recorded, as not on the list: 4/013" in result.output
        assert not (tags_root / NO_FILE).exists()
        assert len(read_list(tags_root / RANKED_LIST_FILE)) == 4

    def test_the_listed_pages_beside_a_refused_one_are_still_recorded(
        self, tags_root: Path
    ) -> None:
        result = CliRunner().invoke(survey_module.app, ["no", "--volume", "4", "12", "999"])

        assert result.exit_code == 1
        assert read_no_pages(tags_root / NO_FILE) == {(4, "012"): ""}
        assert "NOT recorded, as not on the list: 4/999" in result.output

    def test_a_page_number_that_is_not_a_number_records_nothing(self, tags_root: Path) -> None:
        result = CliRunner().invoke(survey_module.app, ["no", "--volume", "4", "12", "x7"])

        assert result.exit_code != 0
        assert not (tags_root / NO_FILE).exists()

    def test_there_has_to_be_a_list(self, tags_root: Path) -> None:
        (tags_root / RANKED_LIST_FILE).unlink()

        result = CliRunner().invoke(survey_module.app, ["no", "--volume", "4", "12"])

        assert result.exit_code != 0
        assert not (tags_root / NO_FILE).exists()


class TestTheSheets:
    def test_a_tile_is_a_page_under_a_caption(self, tmp_path: Path) -> None:
        job = _job(tmp_path, [L_SHAPE, IN_THE_CORNER], {"size": [400, 600], "panels": L_BOXES})

        tile = draw_page_tile(job, "22/062  A #1  box 1 off 30%")

        assert tile.size == (THUMB_SIZE[0], THUMB_SIZE[1] + CAPTION_HEIGHT)
        colours = {colour for _count, colour in tile.getcolors(maxcolors=1 << 24) or []}
        assert (255, 0, 0) in colours  # The trace is drawn.

    def test_a_page_with_no_image_is_still_a_tile(self, tmp_path: Path) -> None:
        job = PageJob(1, "001", "A Title", tmp_path / "p.png", tmp_path / "s.json", tmp_path / "t")

        assert draw_page_tile(job, "1/001").size == (THUMB_SIZE[0], THUMB_SIZE[1] + CAPTION_HEIGHT)

    def test_a_sheet_is_three_tiles_across(self) -> None:
        tiles = [Image.new("RGB", (30, 40), "white") for _ in range(4)]

        sheet = make_sheet(tiles)

        assert sheet.size == (SHEET_COLS * 30, 2 * 40)
