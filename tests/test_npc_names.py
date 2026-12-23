"""pipeline/npc_names.py: which name an NPC portrait gets."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from npc_names import clean, pick_names  # noqa: E402

TEXT = {"sn_guard": "Guard", "sn_thug": "Angry Thug", "sn_q": "???", "sn_ko": "연수",
        "sn_nl": "Mage\\nTenebria{1}", "chrn_m1": "Golem", "chrn_npc1": "Fallback",
        "chrn_c9001": "Secret Hero", "chrn_npc9": "Held"}


def row(ko, key, art):
    return [ko, "", key, art, "", ""]


def test_most_spoken_role_wins_and_the_others_are_kept():
    rows = [row("a", "sn_guard", "npc1_fu.png"), row("b", "sn_thug", "npc1_fu.png")]
    out = pick_names(rows, TEXT, {"a": 2, "b": 9})
    assert out["npc1"] == {"name": "Angry Thug", "key": "sn_thug", "aka": ["Guard"]}


def test_a_tie_goes_to_the_first_row():
    rows = [row("a", "sn_thug", "npc1_fu.png"), row("b", "sn_guard", "npc1_fu.png")]
    assert pick_names(rows, TEXT, {})["npc1"]["name"] == "Angry Thug"


def test_chrn_fallback_only_without_a_story_name():
    out = pick_names([row("a", "sn_q", "npc1_fu.png")], TEXT, {})
    assert out["npc1"]["name"] == "Fallback" and out["m1"]["key"] == "chrn_m1"


def test_heroes_and_held_names_are_left_out():
    rows = [row("a", "sn_guard", "c1001_fu.png"), row("b", "chrn_c9001", "npc2_fu.png")]
    out = pick_names(rows, TEXT, {}, held={"c9001", "npc9"})
    assert not {"c1001", "npc2", "npc9"} & out.keys()


def test_clean_drops_placeholders_and_codes():
    assert clean("Mage\\nTenebria{1}") == "Mage Tenebria"
    assert clean("???") == clean("연수") == clean("Unknown Hero") == clean(None) == ""
