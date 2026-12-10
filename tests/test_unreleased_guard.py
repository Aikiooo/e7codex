"""Guard.is_held must hold every rig of a held base, not only `_1` / known suffixes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from indexing.unreleased import Guard  # noqa: E402


def test_numbered_rigs_of_held_base_are_held():
    g = Guard({"c1189", "c2188"})
    for s in ("c1189", "c1189_1", "c1189_2", "c2188_3"):
        assert g.is_held(s), s


def test_released_neighbours_are_not_held():
    g = Guard({"c1189", "c1046_s02"})
    for s in ("c1188", "c11890", "c1046", "c1046_s01", "c2188_2"):
        assert not g.is_held(s), s
    assert g.is_held("c1046_s02_1")
