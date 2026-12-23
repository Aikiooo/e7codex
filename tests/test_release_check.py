"""ops/release_check.py — the release completeness gate, rule by rule.

Every case builds a throwaway site tree in `tmp_path`: a two-record units.json,
a voice bank, a combat model map, an R2 manifest, PNG poses drawn with Pillow
and a short animated Skill-3 WebP (real RIFF/ANMF chunks, also written by
Pillow) with its rig and `s3.json` sidecar. No real slug, name or art id appears
here — this module ships to the public mirror, which carries no `site/data`
either. Run from the repo root:

    python -m pytest tests/test_release_check.py -q
"""
import json
import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from e7lib.bootstrap import add_source_dirs  # noqa: E402

add_source_dirs(REPO)

import importlib.util  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402


def _gate_module():
    """Import ops/release_check.py by path (ops/ is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "e7_release_check", REPO / "ops" / "release_check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve their module by name
    spec.loader.exec_module(mod)
    return mod


release_check = _gate_module()
check, main = release_check.check, release_check.main

BASE = "c9001"
CARD = "c9001_1"
LAYER = "c9001_2"
PLAIN = "c9002"


# ── fixtures ─────────────────────────────────────────────────────────────────

def make_png(path: Path, *, width: int = 400, height: int = 520,
             shape: str = "ellipse", mode: str = "RGBA") -> Path:
    """Draw a stand-in pose.

    `ellipse` = a hero-ish blob inside transparent margins (its bbox keeps
    transparent pockets, like a real trimmed render); `plate` = a fully painted
    backdrop; `empty` = nothing rendered at all.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    if shape == "plate":
        draw.rectangle([0, 0, width - 1, height - 1], fill=(200, 120, 90, 255))
    elif shape == "empty":
        pass
    else:
        draw.rectangle([20, 20, width - 21, height - 21], fill=(200, 120, 90, 255))
        # Punch the corners back out: a bbox with transparency inside, the way a
        # real character render looks after sharp.trim().
        for box in ((0, 0, 90, 90), (width - 90, 0, width, 90),
                    (0, height - 90, 90, height), (width - 90, height - 90, width, height)):
            draw.rectangle(box, fill=(0, 0, 0, 0))
    if mode != "RGBA":
        im = im.convert(mode)
    im.save(path)
    return path


def full_bank() -> dict:
    return {
        "idle": {"label": "Idle", "takes": {"en": [1], "ja": [1], "ko": [1]}},
        "skill1": {"label": "Skill 1", "takes": {"en": [1, 2], "ja": [1, 2], "ko": [1, 2]}},
    }


# ── Skill 3 fixtures ─────────────────────────────────────────────────────────

def make_webp(path: Path, *, frames: int = 32, duration: int = 40) -> Path:
    """A real animated WebP: Pillow writes the RIFF/ANMF chunks the gate reads.

    Each frame moves a bar and shifts its colour so libwebp keeps every frame
    (identical frames are merged, and a merged set is a still image). The gate
    measures `frames * duration` - 32 x 40 ms = 1280 ms by default, over both
    sanity floors.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    shots = []
    for i in range(frames):
        im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        left = (i % 16) * 3
        ImageDraw.Draw(im).rectangle([left, 0, left + 15, 63],
                                     fill=((i * 8) % 256, 90, 120, 255))
        shots.append(im)
    shots[0].save(path, save_all=True, append_images=shots[1:],
                  duration=duration, loop=0)
    return path


def make_webm(path: Path, *, frames: int = 60, duration: float = 2000.0) -> Path:
    """The EBML skeleton of a one-track WebM: header, Info, one Cluster of SimpleBlocks."""
    def el(ident: str, body: bytes) -> bytes:
        return bytes.fromhex(ident) + (len(body) | 1 << 56).to_bytes(8, "big") + body
    info = el("1549A966", el("2AD7B1", (1_000_000).to_bytes(3, "big"))
              + el("4489", struct.pack(">d", duration)))
    cluster = el("1F43B675", el("E7", b"\0") + el("A3", b"\x81\0\0\x80frame") * frames)
    path.write_bytes(el("1A45DFA3", el("4282", b"webm")) + el("18538067", info + cluster))
    return path


def s3_rig(*anims: str) -> dict:
    return {"animations": {anim: {} for anim in (anims or ("skill1", "skill3"))}}


def s3_plan(*, segments=None, end=2000, camera=None) -> dict:
    """A `combat/s3.json` the viewer can play: one segment, one cam, one shake."""
    return {
        "segments": [{"anim": "skill3", "t": 0}] if segments is None else segments,
        "end": end,
        "camera": [{"t": 0, "kind": "cam", "x": 0.0, "y": 0.0, "dur": 300},
                   {"t": 100, "kind": "shake", "src": "cm9001",
                    "keys": [{"t": 0}, {"t": 40, "x": 5.0, "y": -2.0}]}]
        if camera is None else camera,
    }


def write_s3(combat: Path, slug: str) -> None:
    """The three local files a baked Skill 3 ships, at their minimum."""
    make_webp(combat / "sk3_full.webp")
    (combat / f"{slug}.json").write_text(json.dumps(s3_rig()), "utf-8")
    (combat / "s3.json").write_text(json.dumps(s3_plan()), "utf-8")


def unit(**over) -> dict:
    rec = {
        "id": CARD, "base_id": BASE, "slug": "hero-one", "name": "Hero One",
        "kind": "unit",
        "attribute": "fire", "role": "mage", "rarity": 5,
        "pose": f"assets/{CARD}/pose.png", "thumb": f"assets/{CARD}/thumb.png",
        "new": True, "has_combat": True, "layers": [LAYER],
        "signature_artifacts": [{"id": "art9001"}],
    }
    rec.update(over)
    return rec


class Tree:
    """Paths of one throwaway site tree."""

    def __init__(self, tmp: Path):
        self.root = tmp
        self.site = tmp / "site"
        self.units = self.site / "data" / "units.json"
        self.voices = self.site / "data" / "voices_audio.json"
        self.model_map = tmp / "model_map.json"
        self.roster = tmp / "roster.json"
        self.owners = tmp / "artifact_owners.json"
        self.manifest = self.site / "assets" / "r2_files.txt"

    def write(self, *, units=None, voices=None, model_map=None, roster=None,
              owners=None, manifest=(), pngs=None) -> "Tree":
        (self.site / "data").mkdir(parents=True, exist_ok=True)
        (self.site / "assets").mkdir(parents=True, exist_ok=True)
        records = [unit()] if units is None else units
        self.units.write_text(json.dumps(records), "utf-8")
        self.voices.write_text(
            json.dumps({BASE: full_bank()} if voices is None else voices), "utf-8")
        self.model_map.write_text(
            json.dumps({BASE: "model_alpha"} if model_map is None else model_map), "utf-8")
        self.manifest.write_text("\n".join(manifest), "utf-8")
        if roster is not None:
            self.roster.write_text(json.dumps(roster), "utf-8")
        if owners is not None:
            self.owners.write_text(json.dumps(owners), "utf-8")
        # Every card needs its layer folder (single_card) and two images.
        (self.site / "assets" / LAYER).mkdir(parents=True, exist_ok=True)
        shots = pngs if pngs is not None else {
            f"assets/{CARD}/pose.png": {}, f"assets/{CARD}/thumb.png": {"width": 300, "height": 320},
        }
        for rel, spec in shots.items():
            target = self.site / rel
            if spec is None:
                continue  # deliberately not rendered
            make_png(target, **spec)
        # A playable combat card also ships a baked Skill 3 (clip + rig + sidecar).
        for rec in records:
            if not isinstance(rec, dict) or not rec.get("has_combat"):
                continue
            if str(rec.get("kind") or "unit") != "unit" or not rec.get("id"):
                continue
            combat = self.site / "assets" / str(rec["id"]) / "combat"
            combat.mkdir(parents=True, exist_ok=True)
            write_s3(combat, str(rec["id"]))
        return self

    def arguments(self, *extra: str) -> list[str]:
        return ["--site", str(self.site), "--units", str(self.units),
                "--voices", str(self.voices), "--model-map", str(self.model_map),
                "--roster", str(self.roster), "--owners", str(self.owners),
                "--r2-manifest", str(self.manifest), *extra]

    def run(self, *, manifest=None, **kw):
        """Run check() against this tree; returns (issues, selected count)."""
        units = json.loads(self.units.read_text(encoding="utf-8"))
        voices = json.loads(self.voices.read_text(encoding="utf-8"))
        model_map = json.loads(self.model_map.read_text(encoding="utf-8"))
        if manifest is None:
            manifest = release_check.load_r2_manifest(self.manifest)
        signatures = release_check.load_signature_expectations(self.roster, self.owners)
        return check(units, voices, model_map, self.site, manifest, signatures, **kw)


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path).write()


def failing(issues, rule: str) -> list[str]:
    return [i.line() for i in issues if not i.warn and i.rule == rule]


def warning(issues, rule: str) -> list[str]:
    return [i.line() for i in issues if i.warn and i.rule == rule]


# ── the clean tree ───────────────────────────────────────────────────────────

def test_clean_tree_has_no_issues(tree):
    issues, checked = tree.run()
    assert (issues, checked) == ([], 1)


def test_default_selection_is_new_and_announced(tmp_path):
    t = Tree(tmp_path).write(units=[
        unit(),
        {**unit(id=PLAIN, base_id=PLAIN, slug="plain-hero", name="Plain Hero",
                pose=f"assets/{PLAIN}/pose.png", thumb=f"assets/{PLAIN}/thumb.png",
                new=False, announced=False, layers=[])},
        {**unit(id="c9003", base_id="c9003", slug="announced-hero", name="Announced Hero",
                pose="assets/c9003/pose.png", thumb="assets/c9003/thumb.png",
                new=False, announced=True, layers=[])},
    ])
    _, checked = t.run()
    assert checked == 2  # the plain released unit is not selected
    _, checked_all = t.run(all_units=True)
    assert checked_all == 3


def test_single_unit_selection(tree):
    issues, checked = tree.run(unit=CARD)
    assert (issues, checked) == ([], 1)


def test_unknown_unit_selection_is_an_input_error(tree):
    with pytest.raises(release_check.InputError):
        tree.run(unit="c0000_9")


# ── voices ───────────────────────────────────────────────────────────────────

def test_voices_missing_on_a_new_unit_fails(tree):
    tree.write(voices={})
    assert failing(tree.run()[0], "voices")


def test_voices_missing_on_an_announced_unit_only_warns(tree):
    tree.write(units=[unit(new=False, announced=True)], voices={})
    issues = tree.run()[0]
    assert not failing(issues, "voices")
    assert warning(issues, "voices")


def test_voices_incomplete_language_fails(tree):
    bank = full_bank()
    bank["skill1"]["takes"]["ja"] = []
    tree.write(voices={BASE: bank})
    lines = failing(tree.run()[0], "voices")
    assert len(lines) == 1 and "skill1" in lines[0] and "ja" in lines[0]


def test_voices_title_call_in_one_language_passes(tree):
    # The game ships the title-screen call in fewer languages (Nil: ja only).
    bank = full_bank()
    bank["title"] = {"label": "Title", "takes": {"ja": [1]}}
    tree.write(voices={BASE: bank})
    assert not failing(tree.run()[0], "voices")


def test_voices_title_call_with_no_take_fails(tree):
    bank = full_bank()
    bank["title"] = {"label": "Title", "takes": {}}
    tree.write(voices={BASE: bank})
    lines = failing(tree.run()[0], "voices")
    assert len(lines) == 1 and "title" in lines[0]


def test_voices_event_without_takes_fails(tree):
    bank = full_bank()
    bank["skill1"]["takes"] = {}
    tree.write(voices={BASE: bank})
    assert failing(tree.run()[0], "voices")


# ── combat ───────────────────────────────────────────────────────────────────

def test_combat_required_when_the_model_map_names_the_base(tree):
    tree.write(units=[unit(has_combat=False)])
    assert failing(tree.run()[0], "combat")


def test_combat_required_when_the_model_map_names_the_sibling(tree):
    tree.write(units=[unit(has_combat=False)], model_map={f"{BASE}_1": "model_alpha"})
    assert failing(tree.run()[0], "combat")


def test_combat_passes_when_the_card_has_it(tree):
    assert not failing(tree.run()[0], "combat")


def test_combat_is_skipped_without_a_mapping(tree):
    tree.write(units=[unit(has_combat=False)], model_map={})
    assert not failing(tree.run()[0], "combat")


# ── single_card ──────────────────────────────────────────────────────────────

def test_child_rig_listed_as_its_own_card_fails(tmp_path):
    child = {**unit(id=LAYER, base_id=BASE, slug="hero-one-layer", layers=[],
                    new=False, announced=False)}
    t = Tree(tmp_path).write(units=[unit(), child])
    lines = failing(t.run()[0], "single_card")
    assert len(lines) == 1 and LAYER in lines[0]


def test_layer_without_local_proof_fails(tree):
    (tree.site / "assets" / LAYER).rmdir()
    lines = failing(tree.run()[0], "single_card")
    assert len(lines) == 1 and LAYER in lines[0]


def test_layer_proved_by_a_spine_entry_passes(tree):
    spine = [{"json": f"assets/{LAYER}/{LAYER}.json", "atlas": f"assets/{LAYER}/{LAYER}.atlas"}]
    tree.write(units=[unit(spine=spine)])
    (tree.site / "assets" / LAYER).rmdir()
    assert not failing(tree.run()[0], "single_card")


def test_card_without_layers_is_fine(tree):
    tree.write(units=[unit(layers=[])])
    assert not failing(tree.run()[0], "single_card")


# ── pose / thumb ─────────────────────────────────────────────────────────────

def test_missing_pose_fails(tree):
    (tree.site / "assets" / CARD / "pose.png").unlink()
    tree.write(pngs={f"assets/{CARD}/thumb.png": {"width": 300, "height": 320}})
    assert any("pose.png" in line for line in failing(tree.run()[0], "pose"))


def test_missing_pose_is_excused_by_the_r2_manifest(tree):
    (tree.site / "assets" / CARD / "pose.png").unlink()
    tree.write(pngs={f"assets/{CARD}/thumb.png": {"width": 300, "height": 320}},
               manifest=[f"{CARD}/pose.png"])
    assert not failing(tree.run()[0], "pose")


def test_pose_below_the_short_side_minimum_fails(tree):
    tree.write(pngs={f"assets/{CARD}/pose.png": {"width": 200, "height": 150},
                     f"assets/{CARD}/thumb.png": {"width": 300, "height": 320}})
    assert any("short side" in line for line in failing(tree.run()[0], "pose"))


def test_thumb_below_the_short_side_minimum_fails(tree):
    tree.write(pngs={f"assets/{CARD}/pose.png": {},
                     f"assets/{CARD}/thumb.png": {"width": 60, "height": 80}})
    assert any("short side" in line for line in failing(tree.run()[0], "pose"))


def test_fully_transparent_pose_fails(tree):
    tree.write(pngs={f"assets/{CARD}/pose.png": {"shape": "empty"},
                     f"assets/{CARD}/thumb.png": {"width": 300, "height": 320}})
    assert any("fully transparent" in line for line in failing(tree.run()[0], "pose"))


def test_fully_painted_pose_fails(tree):
    tree.write(pngs={f"assets/{CARD}/pose.png": {"shape": "plate"},
                     f"assets/{CARD}/thumb.png": {"width": 300, "height": 320}})
    assert any("fully painted" in line for line in failing(tree.run()[0], "pose"))


def test_pose_content_under_the_coverage_bound_fails(tree):
    # A sliver at the top of a big frame: big enough overall, tiny content.
    tiny = tree.site / "assets" / CARD / "pose.png"
    make_png(tiny, width=400, height=520, shape="empty")
    with Image.open(tiny) as im:
        im.putpixel((199, 5), (10, 10, 10, 255))
        im.save(tiny)
    assert any("covers only" in line for line in failing(tree.run()[0], "pose"))


def test_pose_without_an_alpha_channel_skips_the_coverage_test(tree):
    tree.write(pngs={f"assets/{CARD}/pose.png": {"shape": "plate", "mode": "RGB"},
                     f"assets/{CARD}/thumb.png": {"width": 300, "height": 320}})
    assert not failing(tree.run()[0], "pose")


def test_card_without_a_thumb_is_not_checked(tree):
    # render/thumbs.js only bakes a thumb for rigs with FX slots; build_index.py
    # then omits the field and the site falls back to pose.png.
    tree.write(units=[unit(thumb=None)])
    assert not failing(tree.run()[0], "pose")


def test_thumb_path_that_does_not_resolve_fails(tree):
    tree.write(units=[unit(thumb=f"assets/{CARD}/thumb-missing.png")])
    assert any("thumb-missing.png" in line for line in failing(tree.run()[0], "pose"))


def test_pose_is_still_checked_when_the_thumb_is_absent(tree):
    tree.write(units=[unit(thumb=None)],
               pngs={f"assets/{CARD}/pose.png": {"shape": "empty"}})
    assert any("fully transparent" in line for line in failing(tree.run()[0], "pose"))


# ── identity ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("field", ["name", "attribute", "role", "rarity"])
def test_identity_missing_field_fails_on_a_released_unit(tree, field):
    tree.write(units=[unit(**{field: None})])
    lines = failing(tree.run()[0], "identity")
    assert len(lines) == 1 and field in lines[0]


@pytest.mark.parametrize("field", ["attribute", "role", "rarity"])
def test_identity_missing_metadata_only_warns_on_an_announced_unit(tree, field):
    tree.write(units=[unit(new=False, announced=True, **{field: None})])
    issues = tree.run()[0]
    assert not failing(issues, "identity")
    lines = warning(issues, "identity")
    assert len(lines) == 1 and field in lines[0]


def test_identity_missing_name_fails_on_an_announced_unit(tree):
    tree.write(units=[unit(new=False, announced=True, name=None)])
    lines = failing(tree.run()[0], "identity")
    assert len(lines) == 1 and "name" in lines[0]


def test_identity_complete_announced_unit_passes(tree):
    tree.write(units=[unit(new=False, announced=True)])
    assert not [i for i in tree.run()[0] if i.rule == "identity"]


def test_identity_unknown_hero_fails(tree):
    tree.write(units=[unit(name="Unknown Hero")])
    assert any("placeholder" in line for line in failing(tree.run()[0], "identity"))


def test_identity_name_equal_to_the_slug_fails(tree):
    tree.write(units=[unit(name=CARD)])
    assert any("slug itself" in line for line in failing(tree.run()[0], "identity"))


# ── signature ────────────────────────────────────────────────────────────────

def test_signature_missing_but_credited_by_the_roster_fails(tmp_path):
    t = Tree(tmp_path).write(
        units=[unit(signature_artifacts=[])],
        roster={"version": 1, "units": {BASE: {"status": "released", "signature": ["art9001"]}}})
    lines = failing(t.run()[0], "signature")
    assert len(lines) == 1 and "art9001" in lines[0]


def test_signature_missing_but_credited_by_artifact_owners_fails(tmp_path):
    t = Tree(tmp_path).write(
        units=[unit(signature_artifacts=[])],
        owners={"unit_to_arts": {BASE: ["art9001"]}, "art_to_unit": {"art9001": BASE}})
    assert failing(t.run()[0], "signature")


def test_signature_is_skipped_without_both_sources(tree):
    tree.write(units=[unit(signature_artifacts=[])])
    assert not failing(tree.run()[0], "signature")


def test_signature_present_passes(tmp_path):
    t = Tree(tmp_path).write(
        roster={"version": 1, "units": {BASE: {"status": "released", "signature": ["art9001"]}}})
    assert not failing(t.run()[0], "signature")


# ── Skill 3: clip present / plays / camera track ─────────────────────────────

def combat_of(tree: Tree) -> Path:
    return tree.site / "assets" / CARD / "combat"


def write_plan(tree: Tree, plan: dict) -> None:
    (combat_of(tree) / "s3.json").write_text(json.dumps(plan), "utf-8")


def write_rig(tree: Tree, rig: dict) -> None:
    (combat_of(tree) / f"{CARD}.json").write_text(json.dumps(rig), "utf-8")


def test_a_baked_skill3_raises_no_s3_issue(tree):
    issues, _ = tree.run()
    assert [i.line() for i in issues if i.rule.startswith("s3_")] == []


def test_s3_clip_is_read_frame_by_frame(tree):
    frames, duration = release_check.webp_animation_length(
        combat_of(tree) / "sk3_full.webp")
    assert (frames, duration) == (32, 1280)


def test_s3_rules_skip_a_card_without_combat(tree):
    tree.write(units=[unit(has_combat=False)])
    (combat_of(tree) / "sk3_full.webp").unlink()
    assert not [i for i in tree.run()[0] if i.rule.startswith("s3_")]


def test_s3_rules_skip_a_non_unit_card(tree):
    # npc* rigs carry has_combat but no detail-page Skill 3 (inventory §G11).
    tree.write(units=[unit(kind="npc")])
    (combat_of(tree) / "sk3_full.webp").unlink()
    assert not [i for i in tree.run()[0] if i.rule.startswith("s3_")]


# C1 — s3_clip_present

def test_s3_clip_missing_on_a_new_card_fails(tree):
    (combat_of(tree) / "sk3_full.webp").unlink()
    lines = failing(tree.run()[0], "s3_clip_present")
    assert len(lines) == 1 and "sk3_full.webp" in lines[0]


def test_s3_clip_missing_on_a_released_card_only_warns(tmp_path):
    t = Tree(tmp_path).write(units=[unit(new=False, announced=False)])
    (combat_of(t) / "sk3_full.webp").unlink()
    issues = t.run(all_units=True)[0]
    assert not failing(issues, "s3_clip_present")
    lines = warning(issues, "s3_clip_present")
    assert len(lines) == 1 and "sk3_full.webp" in lines[0]


# C2 — s3_clip_plays_s3

def test_rig_without_a_skill3_animation_fails(tree):
    write_rig(tree, s3_rig("skill1", "skill2"))
    lines = failing(tree.run()[0], "s3_clip_plays_s3")
    assert any("no skill3 animation" in line and "skill1" in line for line in lines)


def test_rig_with_the_underscore_form_of_skill3_passes(tree):
    write_rig(tree, s3_rig("skill_3_1"))
    write_plan(tree, s3_plan(segments=[{"anim": "skill_3_1", "t": 0}]))
    assert not failing(tree.run()[0], "s3_clip_plays_s3")


def test_missing_combat_rig_fails(tree):
    (combat_of(tree) / f"{CARD}.json").unlink()
    assert any("combat rig" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_unparseable_combat_rig_fails(tree):
    (combat_of(tree) / f"{CARD}.json").write_text("{not json", "utf-8")
    assert any("not valid JSON" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_empty_segment_schedule_fails(tree):
    write_plan(tree, s3_plan(segments=[]))
    assert any("segment schedule is empty" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_schedule_end_at_zero_fails(tree):
    write_plan(tree, s3_plan(end=0))
    assert any("not a positive ms" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_segment_animation_absent_from_the_rig_fails(tree):
    write_rig(tree, s3_rig("skill3", "skill3_1"))
    write_plan(tree, s3_plan(segments=[{"anim": "skill3_2", "t": 0}]))
    assert any("segment animation(s) not on the rig: skill3_2" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_clip_with_too_few_frames_fails(tree):
    make_webp(combat_of(tree) / "sk3_full.webp", frames=10, duration=40)
    assert any("10 frame(s)" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_clip_under_the_duration_floor_fails(tree):
    make_webp(combat_of(tree) / "sk3_full.webp", frames=32, duration=20)
    lines = failing(tree.run()[0], "s3_clip_plays_s3")
    assert any("640 ms" in line for line in lines)


def test_still_webp_is_not_a_playable_clip(tree):
    Image.new("RGBA", (40, 40), (60, 90, 120, 255)).save(combat_of(tree) / "sk3_full.webp")
    assert any("0 frame(s)" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_clip_that_is_not_a_webp_fails(tree):
    (combat_of(tree) / "sk3_full.webp").write_bytes(b"definitely not a webp")
    assert any("does not read as an animated WebP" in line
               for line in failing(tree.run()[0], "s3_clip_plays_s3"))


def test_a_missing_clip_is_not_reported_twice(tree):
    (combat_of(tree) / "sk3_full.webp").unlink()
    issues = tree.run()[0]
    assert failing(issues, "s3_clip_present")
    assert not [i for i in issues
                if i.rule == "s3_clip_plays_s3" and "sk3_full.webp" in i.detail]


# C3 — s3_camera_track

def test_missing_s3_sidecar_only_warns(tree):
    (combat_of(tree) / "s3.json").unlink()
    issues = tree.run()[0]
    assert not failing(issues, "s3_camera_track")
    lines = warning(issues, "s3_camera_track")
    assert len(lines) == 1 and "s3.json" in lines[0]


def test_empty_camera_track_fails(tree):
    write_plan(tree, s3_plan(camera=[]))
    assert any("camera track is empty" in line
               for line in failing(tree.run()[0], "s3_camera_track"))


def test_shake_without_an_xy_key_fails(tree):
    write_plan(tree, s3_plan(camera=[
        {"t": 0, "kind": "cam", "x": 0.0, "y": 0.0, "dur": 300},
        {"t": 100, "kind": "shake", "src": "cm9001", "keys": [{"t": 0}]},
    ]))
    lines = failing(tree.run()[0], "s3_camera_track")
    assert len(lines) == 1 and "no x/y key" in lines[0] and "cm9001" in lines[0]


def test_shake_with_an_xy_key_passes(tree):
    write_plan(tree, s3_plan(camera=[
        {"t": 0, "kind": "cam", "x": 0.0, "y": 0.0, "dur": 300},
        {"t": 100, "kind": "shake", "src": "cm9001",
         "keys": [{"t": 0}, {"t": 40, "y": -3.0}]},
    ]))
    assert not failing(tree.run()[0], "s3_camera_track")


def test_camera_track_of_cam_and_zoom_only_passes(tree):
    write_plan(tree, s3_plan(camera=[
        {"t": 0, "kind": "zoom", "scale": 1.4, "dur": 300},
        {"t": 500, "kind": "cam", "x": 10.0, "y": 0.0, "dur": 300},
    ]))
    assert not failing(tree.run()[0], "s3_camera_track")


# ── CLI / exit codes ─────────────────────────────────────────────────────────

def test_main_exit_0_on_a_complete_release(tree):
    assert main(tree.arguments()) == 0


def test_main_exit_1_on_a_failure(tree):
    tree.write(units=[unit(has_combat=False)])
    assert main(tree.arguments()) == 1


@pytest.mark.parametrize("flag", ["--units", "--voices", "--model-map"])
def test_main_exit_2_when_an_input_is_missing(tree, flag):
    args = tree.arguments()
    args[args.index(flag) + 1] = str(tree.root / "absent.json")
    assert main(args) == 2


@pytest.mark.parametrize("flag", ["--units", "--voices", "--model-map"])
def test_main_exit_2_when_an_input_does_not_parse(tree, flag):
    bad = tree.root / "broken.json"
    bad.write_text("{not json", "utf-8")
    args = tree.arguments()
    args[args.index(flag) + 1] = str(bad)
    assert main(args) == 2


def test_main_exit_2_when_units_json_is_not_a_list(tree):
    tree.units.write_text(json.dumps({"c9001_1": {}}), "utf-8")
    assert main(tree.arguments()) == 2


def test_main_exit_2_when_the_selected_unit_does_not_exist(tree):
    assert main(tree.arguments("--unit", "c0000_9")) == 2


def test_main_all_flag(tmp_path):
    t = Tree(tmp_path).write(units=[
        unit(),
        {**unit(id=PLAIN, base_id=PLAIN, slug="plain-hero", name="Plain Hero",
                pose=f"assets/{PLAIN}/pose.png", thumb=f"assets/{PLAIN}/thumb.png",
                new=False, announced=False, layers=[])},
    ])
    make_png(t.site / "assets" / PLAIN / "pose.png")
    make_png(t.site / "assets" / PLAIN / "thumb.png", width=300, height=320)
    assert main(t.arguments()) == 0        # default: only the new card
    assert main(t.arguments("--all")) == 0


# The VP9 clip (sk3_full.webm) wins over the older WebP, for the gate as for the page.

def test_webm_clip_replaces_the_webp(tree):
    combat = combat_of(tree)
    make_webm(combat / "sk3_full.webm")
    assert release_check.webm_length(combat / "sk3_full.webm") == (60, 2000)
    (combat / "sk3_full.webp").unlink()
    issues = tree.run()[0]
    assert not failing(issues, "s3_clip_present") and not failing(issues, "s3_clip_plays_s3")


@pytest.mark.parametrize("spoil, said", [
    (lambda p: make_webm(p, frames=10), "10 frame(s)"),
    (lambda p: make_webm(p, duration=500.0), "500 ms"),
    (lambda p: p.write_bytes(b"definitely not a webm"), "does not read as a WebM"),
    (lambda p: p.write_bytes(make_webm(p).read_bytes()[:-3]), "does not read as a WebM"),
])
def test_bad_webm_clip_fails_even_beside_a_good_webp(tree, spoil, said):
    spoil(combat_of(tree) / "sk3_full.webm")
    lines = failing(tree.run()[0], "s3_clip_plays_s3")
    assert len(lines) == 1 and "sk3_full.webm" in lines[0] and said in lines[0]
