"""pipeline/roster.py — the single private roster and its fail-closed loader.

`load_roster()` is pure (one JSON file in, one Roster out) and never touches the
real roster here: every case below is a temp file, so no real slug, name or date
appears in this module — it ships to the public mirror, which carries no
`data_external/`. Run from the repo root:

    python -m pytest tests/test_roster.py -q
"""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from e7lib.bootstrap import add_source_dirs  # noqa: E402

add_source_dirs(REPO)

import roster  # noqa: E402
from roster import RosterError, load_roster  # noqa: E402


def write(tmp_path: Path, data, name: str = "roster.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def empty(**sections):
    data = {"version": 1, "units": {}, "artifacts": {}}
    data.update(sections)
    return data


# ── fail closed: a missing roster is an error, not "nothing held" ─────────────

def test_missing_file_raises(tmp_path, monkeypatch):
    monkeypatch.delenv(roster.OPTIONAL_ENV, raising=False)
    with pytest.raises(RosterError):
        load_roster(tmp_path / "absent.json")


def test_missing_file_needs_the_exact_opt_in(tmp_path, monkeypatch):
    missing = tmp_path / "absent.json"
    monkeypatch.setenv(roster.OPTIONAL_ENV, "0")
    with pytest.raises(RosterError):
        load_roster(missing)
    monkeypatch.setenv(roster.OPTIONAL_ENV, "1")
    r = load_roster(missing)
    # An empty roster, for a public-mirror checkout that ships no data_external/.
    assert r.manual_names() == {}
    assert r.manual_artifacts() == {}
    assert r.unreleased_artifacts() == set()
    assert r.announced() == {}
    assert r.signature_artifacts() == {}
    assert r.nameless_public() == set()
    assert r.announced_unknown() == set()
    assert r.manual_unreleased() == set()


def test_the_opt_in_does_not_forgive_a_broken_file(tmp_path, monkeypatch):
    monkeypatch.setenv(roster.OPTIONAL_ENV, "1")
    path = write(tmp_path, {"version": 1, "units": {"notaslug": {"status": "held"}}})
    with pytest.raises(RosterError):
        load_roster(path)


# ── validation ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("entry", [
    {"status": "unknown"},          # not a status
    {},                             # status is required
    {"status": "held", "announced_placeholder": True},   # needs "announced"
    {"status": "released", "announced_placeholder": True},
])
def test_bad_unit_entries_raise(tmp_path, entry):
    path = write(tmp_path, {"version": 1, "units": {"c9001": entry}})
    with pytest.raises(RosterError):
        load_roster(path)


def test_announced_placeholder_needs_announced(tmp_path):
    path = write(tmp_path, {"version": 1, "units": {
        "c9001": {"status": "announced", "announced_placeholder": True},
    }})
    assert load_roster(path).announced_unknown() == {"c9001"}


@pytest.mark.parametrize("key", ["c12", "c90011", "hero1", "art9001", "c9001_"])
def test_bad_unit_key_shape_raises(tmp_path, key):
    path = write(tmp_path, {"version": 1, "units": {key: {"status": "held"}}})
    with pytest.raises(RosterError):
        load_roster(path)


@pytest.mark.parametrize("key", ["art12", "art90011", "art9001a", "c9001"])
def test_bad_artifact_key_shape_raises(tmp_path, key):
    path = write(tmp_path, {"version": 1, "artifacts": {key: {"status": "held"}}})
    with pytest.raises(RosterError):
        load_roster(path)


def test_duplicate_key_raises(tmp_path):
    path = tmp_path / "dupes.json"
    path.write_text(
        '{"version": 1, "units": {'
        '"c9001": {"status": "held"}, "c9001": {"status": "released"}},'
        ' "artifacts": {}}',
        encoding="utf-8")
    with pytest.raises(RosterError, match="duplicate"):
        load_roster(path)


def test_bad_version_raises(tmp_path):
    path = write(tmp_path, {"version": 2, "units": {}, "artifacts": {}})
    with pytest.raises(RosterError):
        load_roster(path)


def test_non_object_entry_raises(tmp_path):
    path = write(tmp_path, {"version": 1, "units": {"c9001": ["held"]}})
    with pytest.raises(RosterError):
        load_roster(path)


# ── the accessors rebuild the old structures exactly ────────────────────────

SMALL = {
    "version": 1,
    "units": {
        "c9001": {"status": "released", "name": "Test Hero",
                  "signature": ["art9001"], "note": "name + signature only"},
        "c9002": {"status": "announced", "release": "2099-01-02"},
        "c9003": {"status": "announced", "name": "Announced Hero",
                  "release": "2099-02-03", "video": "https://example.invalid/v"},
        "c9004": {"status": "held", "name": "Held Hero"},
        "c9005": {"status": "announced", "announced_placeholder": True},
        "c9006": {"status": "released", "nameless_public": True},
    },
    "artifacts": {
        "art9002": {"status": "released", "name": "Sig Art", "rarity": 5,
                    "role": "mage"},
        "art9003": {"status": "held", "name": "Held Art", "rarity": 4,
                    "role": "knight"},
        "art9004": {"status": "announced", "name": "New Art", "rarity": 5,
                    "role": "ranger", "release": "2099-03-04"},
    },
}


@pytest.fixture
def small():
    return SMALL


def test_manual_names_only_carries_the_name(tmp_path, small):
    r = load_roster(write(tmp_path, small))
    assert r.manual_names() == {
        "c9001": {"name": "Test Hero"},
        "c9003": {"name": "Announced Hero"},
        "c9004": {"name": "Held Hero"},       # held units keep their name
    }


def test_manual_artifacts_carries_metadata(tmp_path, small):
    r = load_roster(write(tmp_path, small))
    assert r.manual_artifacts() == {
        "art9002": {"name": "Sig Art", "rarity": 5, "role": "mage"},
        "art9003": {"name": "Held Art", "rarity": 4, "role": "knight"},
        "art9004": {"name": "New Art", "rarity": 5, "role": "ranger"},
    }


def test_hold_lists(tmp_path, small):
    r = load_roster(write(tmp_path, small))
    assert r.unreleased_artifacts() == {"art9003"}
    assert r.manual_unreleased() == {"c9004"}
    assert r.nameless_public() == {"c9006"}
    assert r.announced_unknown() == {"c9005"}


def test_announced_ledger_units_and_artifacts(tmp_path, small):
    r = load_roster(write(tmp_path, small))
    assert r.announced() == {
        "c9002": {"release": "2099-01-02"},
        "c9003": {"release": "2099-02-03", "video": "https://example.invalid/v"},
        "c9005": {},                          # announced, no date: still an entry
        "art9004": {"release": "2099-03-04"},
    }


def test_signature_artifacts_is_a_list_per_unit(tmp_path, small):
    r = load_roster(write(tmp_path, small))
    assert r.signature_artifacts() == {"c9001": ["art9001"]}
    # A copy: mutating the result must not touch the loaded roster.
    r.signature_artifacts()["c9001"].append("art9999")
    assert r.signature_artifacts() == {"c9001": ["art9001"]}


def test_a_mutated_view_does_not_alias_the_roster(tmp_path, small):
    r = load_roster(write(tmp_path, small))
    r.manual_names()["c9001"]["name"] = "Changed"
    r.manual_artifacts()["art9002"]["rarity"] = 1
    assert r.manual_names()["c9001"] == {"name": "Test Hero"}
    assert r.manual_artifacts()["art9002"]["rarity"] == 5
    assert r.announced()["c9005"] == {}
