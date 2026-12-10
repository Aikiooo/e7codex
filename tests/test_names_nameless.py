"""pipeline/names.py::decide_row — the per-row decision, nameless rows included.

pack-28-r4292 ships playable rows whose text.db `chrn_` key is absent (c2188
Psyche, c1189 Nil). Those used to be dropped before the hold check: no name, no
model_map and, the real risk, no entry in unreleased_units.json, so already-
shipped art stayed publishable. decide_row is pure (no keys, no disk), so the
rules are tested directly. Run from the repo root:

    python -m pytest tests/test_names_nameless.py -q
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "pipeline"))

import e7lib.config as config  # noqa: E402

# names.py is a build step: it calls config.require_keys() at import and exits on
# a keyless checkout. decide_row never touches a key, so stand in an empty keymap
# for that one import and restore it right after (no other test sees the stub).
_require_keys = config.require_keys
config.require_keys = lambda hint: {}

import names  # noqa: E402

config.require_keys = _require_keys

decide_row = names.decide_row

# Real table shape: 110 positional columns, empty cells kept.
def pdb_row(cslug, *, key="", rarity="", attribute="", role="", kind="",
            model="", transform=""):
    r = [""] * 110
    r[0], r[3], r[4], r[7], r[8], r[9] = cslug, key, rarity, attribute, role, kind
    r[20], r[21] = model, transform
    return r


MANUAL = {"c5002": {"name": "Bunny Girl Maid Cecilia"}}


def test_nameless_manual_name_gets_record_and_model():
    """MANUAL_NAMES row: normal record at the manual name + the DB's own metadata."""
    row = pdb_row("c5002", key="chrn_c5002", rarity="5", attribute="dark",
                  role="manauser", kind="character", model="cecilia_bunny")

    d = decide_row(row, None, manual_names=MANUAL, nameless_public=set())

    assert d["record"] == {"name": "Bunny Girl Maid Cecilia", "rarity": 5,
                           "attribute": "dark", "role": "manauser"}
    assert d["model"] == "cecilia_bunny"
    assert d["hold"] is False          # announced: kept on the site


def test_nameless_playable_hero_is_held_and_mapped():
    """c2188: no text, playable, not in MANUAL_NAMES -> held, but still mapped."""
    row = pdb_row("c2188", key="chrn_c2188", rarity="5", attribute="aether",
                  role="knight", kind="character", model="psyche",
                  transform="psyche_t")

    d = decide_row(row, None, manual_names={}, nameless_public=set())

    assert d["hold"] is True           # fail closed
    assert d["record"] is None         # no name to publish
    assert d["model"] == "psyche"      # combat viewer can still resolve the rig


def test_nameless_allowlisted_legacy_rig_is_not_held(monkeypatch):
    """c1084 is the already-public legacy Eligos lobby rig (NAMELESS_PUBLIC).

    The set is stubbed, not read from the roster: this module ships to the public
    mirror, which carries no `data_external/`, and the decision under test is
    decide_row's use of the constant — not the roster's contents."""
    monkeypatch.setattr(names, "NAMELESS_PUBLIC", {"c1084"})
    row = pdb_row("c1084", key="chrn_c1084", rarity="1", attribute="none",
                  role="warrior", kind="character", model="ras")

    d = decide_row(row, None, manual_names={})   # nameless_public defaults to it

    assert d["hold"] is False
    assert d["model"] is None          # no combat mapping to an unrelated rig
    assert "c1084" in names.NAMELESS_PUBLIC   # the constant decide_row just read

    # …and it is the allowlist that saves the row: without it the row is held.
    monkeypatch.setattr(names, "NAMELESS_PUBLIC", set())
    assert decide_row(row, None, manual_names={})["hold"] is True


def test_nameless_monster_is_not_held():
    """Non-playable rows (monsters etc.) are not hero units: never held."""
    row = pdb_row("m0246", key="chrn_m0246", kind="monster", model="nixied")

    d = decide_row(row, None, manual_names={}, nameless_public=set())

    assert d["hold"] is False
    assert d["model"] == "nixied"


def test_unknown_hero_stays_held_without_a_model():
    """The game's own 'not announced' placeholder: held, and NO rig staged."""
    row = pdb_row("c6189", key="chrn_unknown", rarity="5", attribute="dark",
                  role="assassin", kind="character", model="kayron_ml")

    d = decide_row(row, names.UNRELEASED_NAME, manual_names={}, nameless_public=set())

    assert d["hold"] is True
    assert d["record"] is None
    assert d["model"] is None


def test_named_row_is_unchanged():
    row = pdb_row("c1001", key="chrn_c1001", rarity="3", attribute="fire",
                  role="knight", kind="character", model="ras")

    d = decide_row(row, "Ras", manual_names={}, nameless_public=set())

    assert d == {"record": {"name": "Ras", "rarity": 3, "attribute": "fire",
                            "role": "knight"},
                 "model": "ras", "hold": False}


def test_aether_is_a_known_element():
    """pack-28's new attribute must survive into the record (not dropped)."""
    assert "aether" in names.ELEMENTS
    row = pdb_row("c2188", rarity="5", attribute="aether", role="knight",
                  kind="character", model="psyche")

    assert decide_row(row, "Psyche", manual_names={},
                      nameless_public=set())["record"]["attribute"] == "aether"


def test_unknown_hero_announced_exception_is_not_held(monkeypatch):
    """ANNOUNCED_UNKNOWN (c6023): placeholder 'Unknown Hero' row, owner-confirmed.

    The exception set is stubbed for the same reason as NAMELESS_PUBLIC above:
    the real one lives in the private roster, and what is under test is that
    decide_row holds a placeholder unless (and only unless) its slug is in it."""
    monkeypatch.setattr(names, "ANNOUNCED_UNKNOWN", {"c6023"})
    row = pdb_row("c6023", key="chrn_unknown", rarity="5", attribute="light",
                  role="knight", kind="character", model="")
    d = decide_row(row, names.UNRELEASED_NAME)
    assert d == {"record": None, "model": None, "hold": False}
    other = pdb_row("c6189", key="chrn_unknown", rarity="5", attribute="light",
                    role="knight", kind="character", model="")
    assert decide_row(other, names.UNRELEASED_NAME)["hold"] is True
