"""indexing.slugs.portrait_layers — the game's base + child portrait model.

The game builds one portrait as base `<id>` + children `<id>_1 .. <id>_3`,
added at the same origin, stopping at the first missing index
(docs/reference/portrait_children.md). The site's card is the `_1` rig; its
`_2`/`_3` siblings are front layers of that card. Pure function on a staged
slug set, so no keys, dump or disk. Run from the repo root:

    python -m pytest tests/test_portrait_layers.py -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from indexing.slugs import portrait_layers  # noqa: E402


def test_three_children_are_ordered_front_layers_of_the_card():
    """X, X_1, X_2, X_3 -> the `_1` card carries `_2` then `_3`."""
    assert portrait_layers({"x", "x_1", "x_2", "x_3"}) == {
        "x_1": ["x_2", "x_3"],
    }


def test_loop_stops_at_the_first_missing_index():
    """X, X_1, X_3 (no X_2) -> no layers: the game's loop breaks at `_2`."""
    assert portrait_layers({"x", "x_1", "x_3"}) == {}


def test_plain_pair_is_unchanged():
    """X, X_1 only -> nothing (the backdrop/character pair behaves as today)."""
    assert portrait_layers({"x", "x_1"}) == {}


def test_numbered_rig_without_its_card_is_not_a_layer():
    """A bare `_2`/`_3` with no staged base/card stays its own slug."""
    assert portrait_layers({"x_2", "x_3"}) == {}
    assert portrait_layers({"x", "x_2", "x_3"}) == {}


def test_variant_base_children_layer_onto_the_variant_card():
    """The rule is per base id, so variant bases (c1046_s02_1) work too."""
    staged = {"c1046_s02", "c1046_s02_1", "c1046_s02_2"}
    assert portrait_layers(staged) == {"c1046_s02_1": ["c1046_s02_2"]}
