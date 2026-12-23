"""pipeline/wallpaper_chars.py: only characters drawn in a picture are linked."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "pipeline")]

from e7lib.config import KEYS_PATH  # noqa: E402

if not KEYS_PATH.exists():          # the module reads the game tables: it needs the key file
    pytest.skip("no private/keys/voice_keys.json", allow_module_level=True)

from wallpaper_chars import CHECKED_FILE, assemble  # noqa: E402

KNOWN = {"c1001": "c1001", "c1002": "c1002", "c9999": "c9999"}


def run(stems, checked, held_ids=(), held_tokens=()):
    return assemble(stems, checked, KNOWN, lambda u: u in held_ids, set(held_tokens))


def ids(links, stem):
    return [r["id"] for r in links.get(stem, [])]


def test_checked_list_is_the_only_source_and_keeps_its_order():
    # assemble() takes no scene evidence at all, so it cannot override the list.
    links, unknown, unchecked = run(["a", "b"], {"a": ["c1002", "c1001"], "b": ["c1001"]})
    assert ids(links, "a") == ["c1002", "c1001"]
    assert {r["src"] for r in links["a"]} == {"checked"}
    assert links["b"][0]["n"] > links["a"][0]["n"]
    assert unknown == [] and unchecked == []


def test_empty_list_and_unchecked_stem_give_no_link():
    links, _, unchecked = run(["empty", "new"], {"empty": []})
    assert links == {}
    assert unchecked == ["new"]


@pytest.mark.parametrize("stem", ["img_intimacy_illust_c1001", "vsu6aa_panic_stage_c1001_play"])
def test_id_in_stem(stem):
    links, _, unchecked = run([stem], {})
    assert links[stem] == [{"id": "c1001", "src": "stem", "n": 100}]
    assert unchecked == [stem]
    assert run([stem], {stem: []})[0] == {}          # the checked list wins


def test_unknown_id_is_reported_not_linked():
    links, unknown, _ = run(["a"], {"a": ["c4040", "c1001"]})
    assert ids(links, "a") == ["c1001"]
    assert unknown == [("a", "c4040")]


def test_held_unit_and_held_stem_token_are_dropped():
    links, _, _ = run(["a", "img_intimacy_illust_c9999"], {"a": ["c9999", "c1001"]},
                      held_ids={"c9999"})
    assert ids(links, "a") == ["c1001"]
    assert "img_intimacy_illust_c9999" not in links
    links, _, unchecked = run(["IMG_c9999_1"], {"IMG_c9999_1": ["c1001"]}, held_tokens={"c9999"})
    assert links == {} and unchecked == []


def test_checked_file_has_only_known_stems_and_base_ids():
    data = ROOT / "site" / "data"
    if not (data / "wallpapers.json").exists() or not (data / "units.json").exists():
        pytest.skip("site data not built")
    walls = json.loads((data / "wallpapers.json").read_text(encoding="utf-8"))
    units = json.loads((data / "units.json").read_text(encoding="utf-8"))
    checked = json.loads((ROOT / "data_external" / CHECKED_FILE).read_text(encoding="utf-8"))["links"]
    # A new pack's artwork may still be unchecked (no link until then, and the build
    # lists it): that must not block a ship. A typo in the file must.
    stale = sorted(set(checked) - {w["stem"] for w in walls})
    assert not stale, f"not wallpapers: {stale}"
    bases = {u.get("base_id") or u["id"] for u in units}
    bad = {(s, i) for s, v in checked.items() for i in v if i not in bases}
    assert not bad
    assert all(len(v) == len(set(v)) for v in checked.values())
