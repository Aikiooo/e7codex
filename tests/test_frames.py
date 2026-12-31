"""The committed profile-frame catalog (pipeline/frames.py -> site/data/frames.json)."""
import json
from pathlib import Path

import pytest

from pipeline import frames

DATA = Path(__file__).resolve().parents[1] / "site" / "data"
CATALOG = json.loads((DATA / "frames.json").read_text(encoding="utf-8"))


def test_every_frame_has_official_text_and_a_known_category():
    cats = {c["id"] for c in CATALOG["categories"]}
    ids = [f["id"] for f in CATALOG["frames"]]
    assert len(ids) == len(set(ids)) == CATALOG["count"] > 300
    for f in CATALOG["frames"]:
        assert f["category"] in cats and f["name"], f["id"]
        if f["category"] != frames.RING_CATEGORY["id"]:
            assert f["desc"], f"{f['id']} is published without its official text"


def test_language_files_name_no_frame_outside_the_catalog():
    ids = {f["id"] for f in CATALOG["frames"]}
    for lang in frames.GAME_LANGS:
        extra = json.loads((DATA / "frames_lang" / f"{lang}.json").read_text(encoding="utf-8"))
        assert set(extra["frames"]) <= ids, lang


def test_one_layout_for_every_frame():
    layout = CATALOG["layout"]
    assert set(layout["bg"]["images"]) == set(frames.BACKGROUNDS)
    assert layout["face"]["scale"] == layout["bg"]["scale"]
    assert not any({"face_box", "size", "fit"} & set(f) for f in CATALOG["frames"])


def test_sheets_hold_every_frame():
    sheets = CATALOG["sheets"]
    assert sheets["cols"] == frames.SHEET_COLS
    assert len(sheets["images"]) == -(-CATALOG["count"] // sheets["cols"] ** 2)


@pytest.mark.parametrize("stem,tag", [
    ("icon_border_pvp_season28_rank_1", "Season 28 · rank 1"),
    ("icon_border_pvp_season28_rank_n", "Season 28 · participation"),
    ("icon_border_ss21_rta006", "RTA season 21 · tier 6"),
    ("clan_tournament_2026_2", "Guild War 2026-2"),
    ("icon_border_pvp_rank_none", ""),
])
def test_file_tag(stem, tag):
    assert frames.file_tag(stem) == tag
