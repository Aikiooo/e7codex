"""pipeline/assets_catalog.py: the static catalog contract and the DMCA guard.

The catalog feeds site/assets.html, so a held slug leaking into any of its files
would publish it. These tests build a synthetic site in tmp_path (never touching
the real dump) and assert the shapes, the sharding, the fail-closed exclusions
and the incremental skip. Contract: docs/reference/assets_page.md.
"""
from __future__ import annotations

import json
import re
import struct
import sys
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pipeline"))
sys.path.insert(0, str(REPO))

import assets_catalog  # noqa: E402


# ── fixtures ────────────────────────────────────────────────────────────────
def png(path: Path, width: int, height: int) -> Path:
    """A valid minimal PNG of the given pixel size (IHDR only body, zlib rows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = b"".join(b"\x00" + b"\x00\x00\x00\xff" * width for _ in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return path


def text(path: Path, body: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def write_json(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def make_site(tmp: Path, patches: list | None = None, units: list | None = None) -> Path:
    root = tmp
    write_json(root / "data_external" / "roster.json", {
        "version": 1,
        "units": {"c0002": {"status": "held"}},
        "artifacts": {},
    })
    write_json(root / "data_external" / "unreleased_units.json",
               {"slugs": ["c0002"], "manual": [], "signal": "test"})

    site = root / "site"
    write_json(site / "data" / "units.json", units if units is not None else [
        {"id": "c0001", "base_id": "c0001", "kind": "unit", "name": "Alpha",
         "hero_name": "Alpha", "slug": "alpha", "released": "2026-01-02"},
        {"id": "c0001_2", "base_id": "c0001", "kind": "unit", "name": "Alpha",
         "released": "2026-01-02"},
        {"id": "c0003", "base_id": "c0003", "kind": "unit", "name": "Gamma",
         "released": "2019-11-13"},
    ])
    write_json(site / "data" / "artifacts.json", [
        {"id": "art0001", "name": "Beta"},
        {"id": "art3_10", "name": "Delta"},
    ])
    write_json(site / "data" / "patches.json", patches if patches is not None else [
        # 2026-01-01 adds Alpha's combat rig source: that file, and only that
        # file, is proven new. 2026-01-02 adds the artifact art and merely
        # CHANGES Gamma's (old, 2019) portrait — a mention must not date anything.
        {"id": "2026-01-02", "date": "2026-01-02", "groups": {"heroes": [
            {"path": "item_arti/art0001_fu.png", "change": "added"},
            {"path": "portrait/c0003.scsp", "change": "changed", "slug": "c0003",
             "unit": "c0003"},
        ]}},
        {"id": "2026-01-01", "date": "2026-01-01", "groups": {"heroes": [
            {"path": "model/alpha_old.scsp", "change": "added", "slug": "c0001",
             "unit": "c0001"},
            {"path": "model/gamma.scsp", "change": "changed", "slug": "c0003",
             "unit": "c0003"},
        ]}},
    ])
    write_json(site / "data" / "voices_audio.json", {
        "c0001": {"emotion": {"label": "Emotion", "takes": {"en": [1]}}},
    })
    write_json(site / "data" / "lang" / "fr.json", {
        "names": {"c0001": "Alpha FR"},
        "artifacts": {"art0001": "Beta FR"},
    })

    assets = site / "assets"
    png(assets / "c0001" / "pose.png", 4, 6)
    png(assets / "c0001" / "pose.webp" if False else assets / "c0001" / "thumb.png", 4, 6)
    text(assets / "c0001" / "thumb.webp")          # display derivative of thumb.png
    png(assets / "c0001" / "face_c0001_l.png", 2, 2)
    png(assets / "c0001" / "c0001.png", 8, 8)
    text(assets / "c0001" / "c0001.atlas", "atlas")
    text(assets / "c0001" / "c0001.json", "{}")
    text(assets / "c0001" / "combat" / "c0001.json", "{}")
    text(assets / "c0001" / "combat" / "rigs.json", "{}")
    text(assets / "c0001" / "combat" / "fx" / "fx_0001.json", "{}")
    # held unit dir + an unresolvable one
    png(assets / "c0002" / "pose.png", 3, 3)
    png(assets / "c9999" / "pose.png", 3, 3)
    # artifacts: one public, one with no record, one held by the roster
    png(assets / "_artifacts" / "art0001_fu.png", 5, 7)
    text(assets / "_artifacts" / "art0001_l.jpg")
    png(assets / "_artifacts" / "art0002_fu.png", 5, 7)
    png(assets / "_artifacts" / "art3_10_fu.png", 2, 2)
    # loose art: a held token in the filename must drop it
    png(assets / "_wallpapers" / "lobby" / "bg_alpha_1.png", 10, 4)
    png(assets / "_wallpapers" / "lobby" / "bg_c0002_1.png", 10, 4)
    # voices: one per owner, one held
    text(site / "voice" / "en" / "voc_c0001_emotion_1.ogg")
    text(site / "voice" / "en" / "voc_c0002_emotion_1.ogg")
    return site


def build(tmp: Path) -> tuple[Path, dict]:
    site = make_site(tmp)
    out = site / "data" / "assets"
    code = assets_catalog.main(["--root", str(tmp), "--site", str(site),
                                "--out", str(out), "--force"])
    assert code == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    return out, index


def all_items(out: Path, index: dict) -> list[dict]:
    items = []
    for shard in index["shards"]:
        items.extend(json.loads((out / shard["file"]).read_text(encoding="utf-8"))["items"])
    return items


# ── the contract ────────────────────────────────────────────────────────────
def test_index_shape_and_categories(tmp_path):
    out, index = build(tmp_path)
    assert index["schema"] == assets_catalog.SCHEMA
    assert index["generator"] == "pipeline/assets_catalog.py"
    assert index["counts"]["entries"] == len(all_items(out, index))
    # data_files excludes index.json itself (7ds contract §2). Each pack writes
    # two files: `patch-<pack>.json` (new) and `patch-<pack>-modified.json`.
    assert index["sizes"]["data_files"] == len(index["shards"]) + 2 * len(index["patches"]) \
        + len(index["search"]["files"]) + len(index["owners"]["files"])
    categories = {entry["path"]: entry for entry in index["categories"]}
    assert "Heroes/Poses" in categories
    assert "Heroes/Combat rigs" in categories
    assert "Artifacts/Full art" in categories
    assert "Voices/en" in categories
    assert categories["Wallpapers/Lobby"]["count"] == 1      # the held one is gone
    tree = {node["path"]: node for node in index["tree"]}
    assert tree["Heroes"]["count"] == sum(entry["count"] for entry in index["categories"]
                                          if entry["path"].startswith("Heroes/"))
    assert [node["path"] for node in tree["Heroes"]["children"]] == sorted(
        [node["path"] for node in tree["Heroes"]["children"]])


def test_item_fields_and_pixels(tmp_path):
    out, index = build(tmp_path)
    items = {item["path"]: item for item in all_items(out, index)}
    pose = items["assets/c0001/pose.png"]
    assert pose["type"] == "texture"
    assert pose["category"] == "Heroes/Poses"
    assert (pose["width"], pose["height"]) == (4, 6)        # read from the PNG header
    assert pose["size"] == (tmp_path / "site" / pose["path"]).stat().st_size
    assert pose["source"] == "c0001" and pose["source_kind"] == "unit"
    assert pose["names"] == {"fr": "Alpha FR"}
    assert pose["id"].startswith("e7a") and len(pose["id"]) == 23
    # The owner is new in pack 2026-01-02 (its `released` date is in that pack's
    # window), so its files are dated there …
    assert pose["first_pack"] == "2026-01-02"
    # … except the one whose own source the older pack ADDED (file proof wins).
    assert items["assets/c0001/combat/c0001.json"]["first_pack"] == "2026-01-01"

    artifact = items["assets/_artifacts/art0001_fu.png"]
    assert artifact["source"] == "art0001" and artifact["source_kind"] == "artifact"
    assert artifact["names"] == {"fr": "Beta FR"}
    assert artifact["first_pack"] == "2026-01-02"
    assert items["assets/_artifacts/art3_10_fu.png"]["source"] == "art3_10"

    voice = items["voice/en/voc_c0001_emotion_1.ogg"]
    assert voice["type"] == "audio"
    assert "Emotion" in voice["name"] and voice["source"] == "c0001"
    assert "names" not in voice                            # voice names embed the unit


def test_webp_derivative_is_the_preview_not_a_second_item(tmp_path):
    out, index = build(tmp_path)
    items = {item["path"]: item for item in all_items(out, index)}
    assert "assets/c0001/thumb.webp" not in items           # display derivative
    assert items["assets/c0001/thumb.png"]["preview"] == "assets/c0001/thumb.webp"
    assert any("display derivative" in reason for reason in index["excluded"])


def test_gated_and_unpublished_files_are_left_out(tmp_path):
    out, index = build(tmp_path)
    paths = {item["path"] for item in all_items(out, index)}
    assert "assets/c0001/combat/c0001.json" in paths
    assert "assets/c0001/combat/rigs.json" not in paths     # not a rig
    assert "assets/c0001/combat/fx/fx_0001.json" not in paths   # -IncludeSkillFx gate
    assert any("skill-FX" in reason for reason in index["excluded"])


def test_held_and_unresolved_never_appear_in_any_catalog_file(tmp_path):
    out, index = build(tmp_path)
    files = sorted(out.glob("*.json"))
    assert files
    assert any(path.name == "owners.json" for path in files)   # the owner table too
    tokens = re.compile(r"[^a-z0-9]+")
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        found = set(tokens.split(text))
        assert not any(token.startswith("c0002") for token in found), path.name
        assert "c9999" not in text and "c0002" not in text, path.name

    # and the report says so, per rule
    reasons = " | ".join(index["excluded"])
    assert "held unit dir" in reasons           # the staged c0002 dir
    assert "held filename token" in reasons     # _wallpapers/bg_c0002_1.png
    assert "voice clip of a held unit" in reasons
    assert index["counts"]["held"] == 3
    assert index["counts"]["unresolved"] == 2   # c9999 dir + art0002 art
    assert "unresolved" in reasons


def test_patch_files_and_search_rows(tmp_path):
    out, index = build(tmp_path)
    patches = {entry["pack"]: entry for entry in index["patches"]}
    assert "2026-01-01" in patches and "2026-01-02" in patches
    ids = json.loads((out / patches["2026-01-01"]["file"]).read_text(encoding="utf-8"))["ids"]
    assert ids == sorted(ids)
    items = {item["id"] for item in all_items(out, index)}
    assert set(ids) <= items
    assert index["patch_unknown"] == index["counts"]["entries"] - sum(
        entry["count"] for entry in index["patches"])

    rows = []
    for entry in index["search"]["files"]:
        rows.extend(json.loads((out / entry["file"]).read_text(encoding="utf-8"))["items"])
    assert len(rows) == index["counts"]["entries"]
    assert {row[0] for row in rows} == items
    for row in rows:
        assert index["shards"][row[3]]["file"].endswith(".json")
        # [id, name, asset_name, shard, owner]: the owner code ("" when loose art)
        assert len(row) == 5
    assert {row[4] for row in rows if row[4]} == {"c0001", "art0001", "art3_10"}


def test_owners_file_lists_released_owners_only(tmp_path):
    out, index = build(tmp_path)
    entry = index["owners"]["files"][0]
    assert entry["file"] == "owners.json" and entry["count"] == index["owners"]["total"]
    data = json.loads((out / "owners.json").read_text(encoding="utf-8"))
    assert data["schema"] == f"{assets_catalog.SCHEMA}-owners"
    assert data["fields"] == assets_catalog.OWNER_FIELDS
    assert data["count"] == len(data["owners"])
    rows = {row["code"]: row for row in data["owners"]}

    # One row per owner with listed files: c0001 (8 items, the held c0002 dir and
    # the unresolvable c9999 dir are gone), art0001 (2) and art3_10 (1).
    assert set(rows) == {"c0001", "art0001", "art3_10"}
    assert rows["c0001"] == {"code": "c0001", "base": "c0001", "kind": "unit",
                             "name": "Alpha", "names": {"fr": "Alpha FR"}, "files": 8}
    assert rows["art0001"] == {"code": "art0001", "base": "art0001", "kind": "artifact",
                               "name": "Beta", "names": {"fr": "Beta FR"}, "files": 2}
    assert rows["art3_10"]["files"] == 1 and rows["art3_10"]["name"] == "Delta"
    owned = sum(1 for item in all_items(out, index) if item.get("source"))
    assert sum(row["files"] for row in rows.values()) == owned

    # Fail closed: a held owner is not in the owner table.
    text = (out / "owners.json").read_text(encoding="utf-8")
    assert "c0002" not in text and "c9999" not in text


def test_owner_base_code_folds_a_variant_unit(tmp_path):
    site = make_site(tmp_path)
    png(site / "assets" / "c0001_2" / "pose.png", 4, 6)
    out = site / "data" / "assets"
    assert assets_catalog.main(["--root", str(tmp_path), "--site", str(site),
                                "--out", str(out), "--force"]) == 0
    rows = {row["code"]: row
            for row in json.loads((out / "owners.json").read_text(encoding="utf-8"))["owners"]}
    # A variant keeps its own row, and names the base it folds onto.
    assert rows["c0001_2"]["base"] == "c0001"
    assert rows["c0001_2"]["files"] == 1
    assert rows["c0001_2"]["name"] == "Alpha"


def dating_site(tmp: Path) -> Path:
    """A site whose changelog can PROVE (or fail to prove) that a file is new.

    Packs: 2026-02-01 adds the artifact art; 2026-02-02 adds the fresh hero's
    portrait rig and merely CHANGES the old hero's; 2026-02-03 only changes.
    `Oldie` released 2019, `Fresh` released 2026-02-02.
    """
    site = make_site(tmp,
                     units=[
                         {"id": "c0100", "base_id": "c0100", "kind": "unit",
                          "name": "Oldie", "hero_name": "Oldie",
                          "released": "2019-11-13"},
                         {"id": "c0200", "base_id": "c0200", "kind": "unit",
                          "name": "Fresh", "hero_name": "Fresh",
                          "released": "2026-02-02"},
                     ],
                     patches=[
                         {"id": "2026-02-03", "date": "2026-02-03",
                          "groups": {"heroes": [
                              {"path": "portrait/c0100.scsp", "change": "changed",
                               "slug": "c0100", "unit": "c0100"},
                              {"path": "model/oldie.scsp", "change": "changed",
                               "slug": "c0100", "unit": "c0100"},
                          ]}},
                         {"id": "2026-02-02", "date": "2026-02-02",
                          "groups": {"heroes": [
                              {"path": "portrait/c0200.scsp", "change": "added",
                               "slug": "c0200", "unit": "c0200"},
                              {"path": "portrait/c0200.atlas", "change": "added",
                               "slug": "c0200", "unit": "c0200"},
                              {"path": "portrait/c0100.scsp", "change": "changed",
                               "slug": "c0100", "unit": "c0100"},
                          ]}},
                         {"id": "2026-02-01", "date": "2026-02-01",
                          "groups": {"art": [
                              {"path": "item_arti/art0500_fu.png", "change": "added"},
                          ]}},
                     ])
    write_json(site / "data" / "artifacts.json", [{"id": "art0500", "name": "Trinket"}])
    assets = site / "assets"
    png(assets / "c0100" / "pose.png", 4, 6)
    text(assets / "c0100" / "c0100.atlas", "atlas")
    text(assets / "c0100" / "c0100.json", "{}")
    png(assets / "c0200" / "pose.png", 4, 6)
    png(assets / "c0200" / "thumb.png", 4, 6)
    text(assets / "c0200" / "c0200.atlas", "atlas")
    text(assets / "c0200" / "c0200.json", "{}")
    png(assets / "_artifacts" / "art0500_fu.png", 5, 7)
    # a pack card's own preview images: they carry the pack they preview but are
    # NOT game assets new in it
    png(assets / "_patches" / "2026-02-02" / "banner__c0200.png", 6, 6)
    return site


def test_first_pack_needs_proof_never_a_mention(tmp_path):
    site = dating_site(tmp_path)
    out = site / "data" / "assets"
    assert assets_catalog.main(["--root", str(tmp_path), "--site", str(site),
                                "--out", str(out), "--force"]) == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    items = {item["path"]: item for item in all_items(out, index)}

    # a "changed" entry in 2026-02-02 and 2026-02-03 proves nothing: the old
    # hero keeps "No pack recorded" for every file the packs only touched.
    for path in ("assets/c0100/pose.png", "assets/c0100/c0100.json",
                 "assets/c0100/c0100.atlas"):
        assert "first_pack" not in items[path], path

    # a newly added owner's files are dated in the pack that added it …
    assert items["assets/c0200/pose.png"]["first_pack"] == "2026-02-02"
    assert items["assets/c0200/c0200.json"]["first_pack"] == "2026-02-02"
    # … and the artifact art by its own added raw file, one pack earlier.
    assert items["assets/_artifacts/art0500_fu.png"]["first_pack"] == "2026-02-01"

    # no pack is invented for a pack that only changed files
    assert "2026-02-03" not in {entry["pack"] for entry in index["patches"]}
    # a file is only in ONE pack file: the oldest one that proves it
    for entry in index["patches"]:
        ids = json.loads((out / entry["file"]).read_text(encoding="utf-8"))["ids"]
        assert len(ids) == len(set(ids))


def test_pack_previews_are_no_longer_catalogued(tmp_path):
    """The pack-card previews (`assets/_patches/<pack>/…`) are retired: the
    journal that rendered them is gone, so nothing generates, publishes or
    catalogues them. The folder may still sit on disk — it must be walked OUT."""
    site = dating_site(tmp_path)
    out = site / "data" / "assets"
    assert assets_catalog.main(["--root", str(tmp_path), "--site", str(site),
                                "--out", str(out), "--force"]) == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    paths = {item["path"] for item in all_items(out, index)}
    assert not any(path.startswith("assets/_patches/") for path in paths)
    assert not any(category["path"].startswith("Patches") for category in index["categories"])
    assert any("retired pack-card previews" in reason for reason in index["excluded"])
    assert index["excluded"]["local-only: retired pack-card previews "
                             "(no longer generated or published)"] == 1


def modified_ids(out: Path, index: dict, pack: str) -> list[str]:
    entry = {row["pack"]: row for row in index["patches"]}[pack]
    data = json.loads((out / entry["modified_file"]).read_text(encoding="utf-8"))
    assert data["schema"] == f"{assets_catalog.SCHEMA}-modified"
    assert data["pack"] == pack and data["change"] == "changed"
    assert data["count"] == len(data["ids"]) and data["ids"] == sorted(data["ids"])
    return data["ids"]


def test_modified_list_is_the_changed_proof(tmp_path):
    """`Modified` = published files whose OWN raw source the pack CHANGED — the
    same exact mapping as `first_pack`, run over the changed rows. A pack that
    only added a file does not list it as modified, and the `first_pack` dating
    is untouched."""
    site = dating_site(tmp_path)
    out = site / "data" / "assets"
    assert assets_catalog.main(["--root", str(tmp_path), "--site", str(site),
                                "--out", str(out), "--force"]) == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    items = {item["path"]: item for item in all_items(out, index)}

    # 2026-02-02 changed portrait/c0100.scsp → the rig JSON, its pose and (from
    # the .sct/.atlas rules) whatever else that raw file makes.
    changed = modified_ids(out, index, "2026-02-02")
    expected = {items["assets/c0100/c0100.json"]["id"], items["assets/c0100/pose.png"]["id"]}
    assert expected <= set(changed)
    # … but never a file that pack only ADDED (the fresh hero's rig, the artifact art)
    assert items["assets/c0200/c0200.json"]["id"] not in changed
    # 2026-02-01 only ADDED the artifact art: no modified list content there
    assert modified_ids(out, index, "2026-02-01") == []
    # and the dating still says "not new" for the changed-only files
    assert "first_pack" not in items["assets/c0100/c0100.json"]
    # every modified id is a listed item, and each pack's count matches the file
    listed = {item["id"] for item in items.values()}
    for entry in index["patches"]:
        ids = modified_ids(out, index, entry["pack"])
        assert set(ids) <= listed
        assert entry["modified"] == len(ids)


def test_modified_list_never_carries_a_held_slug(tmp_path):
    """Fail closed: a held unit's changed raw file has no catalog item, so it can
    never appear in a modified list (and no held token reaches the JSON)."""
    site = make_site(tmp_path, patches=[
        {"id": "2026-03-01", "date": "2026-03-01", "groups": {"heroes": [
            {"path": "portrait/c0002.scsp", "change": "changed", "slug": "c0002"},
            {"path": "portrait/c0001.scsp", "change": "changed", "slug": "c0001"},
        ]}},
    ])
    out = site / "data" / "assets"
    assert assets_catalog.main(["--root", str(tmp_path), "--site", str(site),
                                "--out", str(out), "--force"]) == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    ids = modified_ids(out, index, "2026-03-01")
    assert ids                                                # the released file is listed
    items = {item["id"]: item for item in all_items(out, index)}
    assert {items[i]["source"] for i in ids} == {"c0001"}       # never the held c0002
    text = (out / "patch-2026-03-01-modified.json").read_text(encoding="utf-8").lower()
    assert "c0002" not in text


def test_second_run_is_up_to_date_and_writes_nothing(tmp_path):
    out, first = build(tmp_path)
    index_path = out / "index.json"
    before = index_path.stat().st_mtime_ns
    code = assets_catalog.main(["--root", str(tmp_path), "--site", str(tmp_path / "site"),
                                "--out", str(out)])
    assert code == 0
    assert index_path.stat().st_mtime_ns == before          # nothing rewritten
    assert json.loads(index_path.read_text(encoding="utf-8"))["fingerprint"] == first["fingerprint"]


def test_catalog_without_the_site_build_fails_closed(tmp_path):
    write_json(tmp_path / "data_external" / "unreleased_units.json", {"slugs": []})
    write_json(tmp_path / "data_external" / "roster.json", {"version": 1})
    (tmp_path / "site" / "data").mkdir(parents=True)
    code = assets_catalog.main(["--root", str(tmp_path), "--site", str(tmp_path / "site"),
                                "--out", str(tmp_path / "out")])
    assert code == 2                                        # run the site build first
