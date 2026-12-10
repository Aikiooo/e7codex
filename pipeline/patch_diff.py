"""
Turn a `tree_diff.txt` (produced by `<dump>/compare_trees.py`) into a patch
entry in site/data/patches.json — the pack history the Data packs page reads
(`pipeline/assets_catalog.py`: `first_pack` proof and the "Modified" list) and
the leak gate scans.

tree_diff.txt format (three sections):
    === ADDED (only in new) ===
    <relpath>
    === REMOVED (only in old) ===
    <relpath>
    === CHANGED (size differs) ===
    <relpath>\t<oldsize> -> <newsize>

Each path is classified by top folder (heroes / art / effects / engine / other)
and, where it carries a c-slug (portrait/cNNNN, model/<herostem>, face_cNNNN…),
mapped to a display name. Every pack is kept: the file has no roll-off, no
preview images and no Pages file budget left to police (the Updates pack journal
that rendered those cards was retired 2026-12-10).

Usage:
  python pipeline/patch_diff.py [diff.txt] --id <patch-id> \
      --label "<old> -> <new>" --old output --new output_new
"""
from __future__ import annotations
import argparse, json, re, sys
from datetime import date
from pathlib import Path

THIS = Path(__file__).resolve()
REPO = THIS.parents[1]
SITE = REPO / "site"
ASSETS = SITE / "assets"
sys.path.insert(0, str(THIS.parent))
from prepare_combat_assets import load_kebab_to_cslug, map_stem  # noqa: E402
try:
    from e7lib.config import TREE_DIFF                # <dump>/tree_diff.txt
except Exception:
    TREE_DIFF = None
# Artifacts belonging to an unreleased unit (art carries no unit link, so the
# unit-slug guard misses them). Single source of truth in indexing/tables.py.
sys.path.insert(0, str(REPO))
try:
    from indexing.tables import UNRELEASED_ARTIFACTS  # noqa: E402
except Exception:
    UNRELEASED_ARTIFACTS = set()

# Top-folder -> display group. Anything unlisted falls into "other".
AREA = {
    "model": "heroes", "portrait": "heroes",
    "face": "art", "img": "art", "cut": "art", "banner": "art",
    "story": "art", "item": "art", "bgpack": "art", "episode": "art",
    "effect": "effects", "spani": "effects",
    "bin64": "engine", "bin": "engine", "text": "engine", "db": "engine",
}
GROUP_ORDER = ["heroes", "art", "effects", "engine", "other"]
GROUP_LABEL = {"heroes": "Heroes", "art": "Artwork", "effects": "Effects",
               "engine": "Engine / data", "other": "Other"}

SLUG_RE = re.compile(r"\b((?:npc|pet_|af|m9)?c?\d{3,5}(?:_[a-z0-9]+)?)\b")
_EXT_RE = re.compile(r"\.(scsp|atlas|sct|png|webp|jpg|timeline|particle|cfx|bin|db|unpacked)$")


def strip_exts(name: str) -> str:
    prev = None
    while prev != name:
        prev = name
        name = _EXT_RE.sub("", name)
    return name


def stem_of(path: str) -> str:
    return strip_exts(path.rsplit("/", 1)[-1])


def resolve_slug(path: str, kebab_map: dict, staged: set[str]) -> str | None:
    """Best-effort path -> staged c-slug. None when no staged unit matches."""
    top = path.split("/", 1)[0]
    stem = stem_of(path)
    if top == "portrait":
        # portrait files are already c-slug keyed (c2053, c1019_s01, npc1467)
        base = stem
        return base if base in staged else None
    if top == "model":
        return map_stem(stem, kebab_map, staged)
    # art files embed the slug in the filename: face_c1019_..., sk_c1019_3
    m = SLUG_RE.search(stem)
    if m and m.group(1) in staged:
        return m.group(1)
    # SLUG_RE's \b never fires inside an underscore run (img_illust_c2185,
    # face_c1019_normal), so fall back to alphanumeric-token extraction and match
    # a staged c-slug. Try the bare token, then its _1 sibling — dual / PRIMARY_SWAP
    # units (e.g. c2185 backdrop + c2185_1 character) key their art on the bare id.
    for tok in re.split(r"[^a-z0-9]+", stem.lower()):
        if re.fullmatch(r"(?:npc|pet|af|m9)?c?\d{3,5}(?:_[a-z0-9]+)?", tok):
            if tok in staged:
                return tok
            if f"{tok}_1" in staged:
                return f"{tok}_1"
    return None


def classify(path: str) -> str:
    top = path.split("/", 1)[0]
    return AREA.get(top, "other")


# Files that are NOT part of the shipped data pack — they're intermediate
# artifacts we create locally (e.g. `.scsp.unpacked` = an LZ4-decompressed copy
# of a `.scsp` produced while unpacking rigs). They pollute a tree diff with
# phantom "added/removed" rows that look like hero changes but aren't, so drop
# them before building the patch entry.
def is_derived(path: str) -> bool:
    if path.endswith(".unpacked"):
        return True
    # cdn_sync's staging state file is written inside the staging tree
    # (RELEASE_RUNBOOK step 2), so it lands at output/.state.json and shows up as
    # a phantom "changed" row. It is pipeline bookkeeping, never a game asset —
    # the only dotfile the packs produce.
    return Path(path).name.startswith(".")


def parse_diff(text: str):
    """-> (added[list[str]], removed[list[str]], changed[list[(path,old,new)]])"""
    added, removed, changed = [], [], []
    bucket = None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("=== ADDED"):
            bucket = "a"; continue
        if s.startswith("=== REMOVED"):
            bucket = "r"; continue
        if s.startswith("=== CHANGED"):
            bucket = "c"; continue
        if bucket == "a":
            added.append(s)
        elif bucket == "r":
            removed.append(s)
        elif bucket == "c":
            # "<path>\t<old> -> <new>"
            if "\t" in s:
                p, rest = s.split("\t", 1)
                mm = re.match(r"\s*(\d+)\s*->\s*(\d+)", rest)
                if mm:
                    changed.append((p, int(mm.group(1)), int(mm.group(2))))
                    continue
            changed.append((s, None, None))
    return added, removed, changed


def load_unreleased() -> set[str]:
    """c-slugs the game still labels "Unknown Hero" (unannounced). The Updates
    view must not reveal these — even the changed file PATH (e.g. model/kayron)
    leaks the name — so any row resolving to one is dropped entirely. See
    pipeline/names.py + pipeline/build_index.py."""
    p = REPO / "data_external" / "unreleased_units.json"
    if not p.exists():
        return set()
    return set(json.loads(p.read_text(encoding="utf-8")).get("slugs", []))


def build_entry(diff_path: Path, pid: str, label: str, old: str, new: str, when: str):
    kebab_map = load_kebab_to_cslug()
    staged = {d.name for d in ASSETS.iterdir() if d.is_dir()}
    names = {}
    units = json.loads((SITE / "data" / "units.json").read_text(encoding="utf-8"))
    for u in units:
        nm = u.get("hero_name") or u.get("name")
        if nm:
            names[u["id"]] = nm

    unreleased = load_unreleased()

    def is_unreleased(slug: str) -> bool:
        # slug-or-base test, matching build_index (c6023, c6023_s01, c6023_1, …)
        return slug in unreleased or any(
            slug == u or slug.startswith(u + "_") for u in unreleased)

    # Path-token guard for rows resolve_slug can't map (face/c2158_sd01_s.png
    # shipped as a public path-only row this way). Matches each held slug as a
    # CONSECUTIVE token sequence so a held _1 variant never drops the released
    # base's rows.
    _held_parts = [parts for u in unreleased
                   if (parts := tuple(p for p in re.split(r"[^a-z0-9]+", u.lower()) if p))]

    def path_refs_unreleased(path: str) -> bool:
        toks = [t for t in re.split(r"[^a-z0-9]+", path.lower()) if t]
        return any(tuple(toks[i:i + len(parts)]) == parts
                   for parts in _held_parts
                   for i, t in enumerate(toks) if t == parts[0])

    added, removed, changed = parse_diff(diff_path.read_text(encoding="utf-8"))
    added = [p for p in added if not is_derived(p)]
    removed = [p for p in removed if not is_derived(p)]
    changed = [(p, o, n) for (p, o, n) in changed if not is_derived(p)]

    unrel_arti = {a.lower() for a in UNRELEASED_ARTIFACTS}

    def make(path: str, change: str, old_sz=None, new_sz=None) -> dict | None:
        slug = resolve_slug(path, kebab_map, staged)
        if slug and is_unreleased(slug):
            return None    # unannounced unit — never surface it in Updates
        if path_refs_unreleased(path):
            return None    # unresolved path naming a held slug (face/c2158_…)
        if unrel_arti and (set(re.split(r"[^a-z0-9]+", path.lower())) & unrel_arti):
            return None    # unreleased unit's artifact art (e.g. art0243 Ludwig)
        # Dual / PRIMARY_SWAP units key their art on the bare slug (img_illust_c2185)
        # but the staged, named dir is the _1 sibling — upgrade so the row names
        # the unit and the catalog's model/<stem> → combat rig mapping lands on
        # the right dir (assets/<slug>/combat/).
        if slug and slug not in names and f"{slug}_1" in names:
            slug = f"{slug}_1"
        e = {"path": path, "change": change}
        if old_sz is not None:
            e["old_size"] = old_sz; e["new_size"] = new_sz
        if slug:
            e["slug"] = slug
            if slug in names:
                e["name"] = names[slug]
        return e

    items = [it for it in (
        [make(p, "added") for p in added]
        + [make(p, "removed") for p in removed]
        + [make(p, "changed", o, n) for p, o, n in changed]
    ) if it is not None]
    n_hidden = (len(added) + len(removed) + len(changed)) - len(items)

    groups: dict[str, list] = {g: [] for g in GROUP_ORDER}
    for it in items:
        groups[classify(it["path"])].append(it)
    groups = {g: v for g, v in groups.items() if v}

    # Counts reflect what's actually shown (unreleased rows excluded).
    counts = {"added": sum(1 for it in items if it["change"] == "added"),
              "removed": sum(1 for it in items if it["change"] == "removed"),
              "changed": sum(1 for it in items if it["change"] == "changed")}
    if n_hidden:
        print(f"  (suppressed {n_hidden} unreleased-unit row(s) from this patch)")

    return {
        "id": pid,
        "label": label,
        "date": when,
        "old": old,
        "new": new,
        "counts": counts,
        "groups": groups,
    }


def signature(entry: dict) -> tuple:
    """Content fingerprint of a patch entry, computed from its groups so it works
    on both freshly-built and already-stored entries. Two entries with the same
    signature describe the SAME pack diff (regardless of which day we deployed)."""
    items = []
    for g in (entry.get("groups") or {}).values():
        for it in g:
            items.append((it.get("path"), it.get("change"),
                          it.get("old_size"), it.get("new_size")))
    return tuple(sorted(str(x) for x in items))


def has_changes(entry: dict) -> bool:
    return any(entry.get("groups", {}).values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("diff", nargs="?", default=str(TREE_DIFF) if TREE_DIFF else "tree_diff.txt",
                    help="tree_diff.txt (new vs old pack file list); defaults to "
                         "paths.TREE_DIFF, i.e. <dump>/tree_diff.txt")
    ap.add_argument("--id", default=date.today().isoformat(),
                    help="stable patch id; defaults to today's date. Pass an explicit id "
                         "(e.g. a game version/codename) to override. NOTE: entries are "
                         "de-duplicated by DIFF CONTENT, not by id — re-running with the "
                         "same tree_diff.txt won't create a second dated entry.")
    ap.add_argument("--label", default=None,
                    help="optional headline (e.g. a game version). When omitted the card "
                         "just reads 'Data pack' + the date — do NOT default to the internal "
                         "output/output_new dir names (meaningless to users).")
    ap.add_argument("--old", default="output", help="prior-pack dir (recorded, not displayed)")
    ap.add_argument("--new", default="output_new", help="new-pack dir (recorded, not displayed)")
    ap.add_argument("--date", default=date.today().isoformat())
    a = ap.parse_args()

    entry = build_entry(Path(a.diff), a.id, a.label, a.old, a.new, a.date)

    out = SITE / "data" / "patches.json"
    existing = []
    if out.exists():
        try:
            existing = json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            existing = []

    # Self-healing content dedup: walk [new] + existing (most-recent first) and
    # collapse any entries sharing a signature to ONE, keeping the EARLIEST date
    # (when that pack first appeared). This stops the same stale tree_diff.txt
    # from being re-stamped under a new date every deploy, AND retroactively
    # merges any duplicates already in the file. Empty diffs are dropped entirely.
    by_sig: dict[tuple, dict] = {}
    by_id: dict[str, dict] = {}
    order: list[dict] = []
    for p in ([entry] if has_changes(entry) else []) + existing:
        if not has_changes(p):
            continue
        s = signature(p)
        pid = p.get("id")
        if s in by_sig:
            # Identical content re-stamped on another day → keep one, earliest date.
            kept = by_sig[s]
            if (p.get("date") or "") < (kept.get("date") or ""):
                kept["date"] = p.get("date"); kept["id"] = p.get("id", kept.get("id"))
            continue
        if pid is not None and pid in by_id:
            # SAME pack id, DIFFERENT content — i.e. the same pack re-rendered after
            # this tool's logic changed (slug resolution, dropped rows, …). Without
            # this guard the two runs have different signatures and BOTH survive,
            # duplicating the pack. Walk order is newest-built first, so keep the
            # first occurrence and drop the stale re-render.
            continue
        by_sig[s] = p
        if pid is not None:
            by_id[pid] = p
        order.append(p)
    patches = order
    out.write_text(json.dumps(patches, ensure_ascii=False, indent=1), encoding="utf-8")

    c = entry["counts"]
    fresh = has_changes(entry) and signature(entry) == signature(patches[0]) if patches else False
    print(f"[patch {a.id}] added={c['added']} removed={c['removed']} changed={c['changed']}"
          + ("" if has_changes(entry) else "  (no changes — not added)"))
    if has_changes(entry) and not fresh:
        print("  (identical to an existing entry — collapsed, no new dated row)")
    for g, v in entry["groups"].items():
        named = sum(1 for x in v if x.get("name"))
        print(f"  {g}: {len(v)} entries ({named} named)")
    print(f"-> {out}  ({len(patches)} patch(es) retained)")



if __name__ == "__main__":
    main()
