"""Build data_external/artifact_owners.json — unit base id ↔ signature artifact.

Epic Seven does not store "this artifact belongs to hero X" in equip_item.db.
CeciliaBot's banner timeline does: when a limited/covenant drop ships a *new*
hero with a *new* artifact, those are the marketing/signature pair.

Source (fetched live):
  https://github.com/CeciliaBot/CeciliaBot.github.io/tree/master/data/timeline
  Each entry: { "c": [{"id": "<hero-kebab>", "new": true}],
                "a": [{"id": "<art-kebab>",  "new": true}], ... }

Resolve kebabs via local snapshots:
  data_external/HeroDatabase.json  → c####
  data_external/Artifacts.json     → art####

This is a **bootstrap** for historical ownership. Going forward, prefer growing
`artifact_owners.json` from our own data:

  - `enrich_updates.py` auto-learns unique class 1:1 pairs from substory
    `artifact=ef…` + featured cast (collabs work well; Panic rows often have no
    artifact= cols — use SIGNATURE_ARTIFACTS until the next normal event).
  - First-seen owner always wins (never overwrite).
  - Manual SIGNATURE_ARTIFACTS in enrich_updates for brand-new EEs ahead of
    both CeciliaBot and auto-learn.

The game `equip_item.db` does **not** store a hero owner on artifacts — only
class restriction — so full automatic ownership from the pack alone is not
possible; event co-occurrence + banner timelines are the practical signals.

Usage:
  python pipeline/artifact_owners.py           # bootstrap / refresh from CB
  python pipeline/artifact_owners.py --offline # keep existing file
  python pipeline/enrich_updates.py                  # also auto-learns new pairs
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data_external"
OUT = DATA / "artifact_owners.json"
HEROES = DATA / "HeroDatabase.json"
ARTS = DATA / "Artifacts.json"
TIMELINE_API = (
    "https://api.github.com/repos/CeciliaBot/CeciliaBot.github.io/"
    "contents/data/timeline"
)
TIMELINE_RAW = (
    "https://raw.githubusercontent.com/CeciliaBot/CeciliaBot.github.io/"
    "master/data/timeline/"
)
UA = {"User-Agent": "e7codex-artifact-owners/1.0"}


def _get_json(url: str) -> object:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_hero_kebab_to_cid() -> dict[str, str]:
    raw = json.loads(HEROES.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for k, v in raw.items():
        cid = (v.get("id") or "").lower()
        if not cid:
            continue
        out[k.lower()] = cid
        if v.get("_id"):
            out[str(v["_id"]).lower()] = cid
    return out


def load_art_kebab_to_aid() -> dict[str, str]:
    raw = json.loads(ARTS.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for k, v in raw.items():
        aid = (v.get("id") or "").lower()
        if not aid:
            continue
        out[k.lower()] = aid
        if v.get("_id"):
            out[str(v["_id"]).lower()] = aid
    return out


def fetch_timeline_lists() -> list[tuple[str, list]]:
    listing = _get_json(TIMELINE_API)
    files = [
        x["name"]
        for x in listing
        if isinstance(x, dict) and str(x.get("name", "")).endswith(".json")
    ]
    out: list[tuple[str, list]] = []
    for name in files:
        try:
            data = _get_json(TIMELINE_RAW + name)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            print(f"  ! skip {name}: {e}", flush=True)
            continue
        if isinstance(data, list):
            out.append((name, data))
            print(f"  {name}: {len(data)} entries", flush=True)
    return out


_ROLE_NORM = {
    "soul-weaver": "manauser", "manauser": "manauser",
    "thief": "assassin", "assassin": "assassin",
    "warrior": "warrior", "knight": "knight",
    "ranger": "ranger", "mage": "mage",
}


def _norm_role(r: str | None) -> str | None:
    if not r:
        return None
    return _ROLE_NORM.get(str(r).lower(), str(r).lower())


def load_hero_roles() -> dict[str, str]:
    """c#### → normalized class (from HeroDatabase)."""
    raw = json.loads(HEROES.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for _k, v in raw.items():
        if not isinstance(v, dict):
            continue
        cid = (v.get("id") or "").lower()
        if not cid:
            continue
        role = _norm_role(v.get("role") or v.get("class"))
        if role:
            out[cid] = role
    return out


def load_art_roles() -> dict[str, str]:
    """art#### → normalized class (from Artifacts.json)."""
    raw = json.loads(ARTS.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for _k, v in raw.items():
        if not isinstance(v, dict):
            continue
        aid = (v.get("id") or "").lower()
        if not aid:
            continue
        role = _norm_role(v.get("role") or v.get("class") or v.get("exclusive"))
        # CeciliaBot stores class as tags sometimes; also check rarity-only rows.
        if not role and isinstance(v.get("tags"), list):
            for t in v["tags"]:
                nr = _norm_role(str(t))
                if nr in _ROLE_NORM.values() or nr in (
                    "warrior", "knight", "ranger", "mage", "manauser", "assassin"
                ):
                    role = nr
                    break
        if role:
            out[aid] = role
    return out


def _candidate_pairs(
    new_c: list[tuple[str, str]],  # (cid, kebab)
    new_a: list[tuple[str, str]],  # (aid, kebab)
    hero_roles: dict[str, str],
    art_roles: dict[str, str],
) -> list[tuple[str, str, str, str]]:
    """Pick safe unit↔art pairs from one timeline entry.

    Never cartesian-product multi-new banners (that produced Kayron→Celestine).
    Rules, in order:
      1. Single new hero + single new art → pair (still reject hard role clash).
      2. Else unique class 1:1 matches (one unit of class X + one art of class X).
    """
    out: list[tuple[str, str, str, str]] = []
    if len(new_c) == 1 and len(new_a) == 1:
        cid, ck = new_c[0]
        aid, ak = new_a[0]
        ur, ar = hero_roles.get(cid), art_roles.get(aid)
        if ur and ar and ur != ar:
            return []  # refuse known cross-class (e.g. assassin↔manauser)
        out.append((cid, aid, ck, ak))
        return out

    units_by_role: dict[str, list[tuple[str, str]]] = {}
    for cid, ck in new_c:
        r = hero_roles.get(cid)
        if r:
            units_by_role.setdefault(r, []).append((cid, ck))
    arts_by_role: dict[str, list[tuple[str, str]]] = {}
    for aid, ak in new_a:
        r = art_roles.get(aid)
        if r:
            arts_by_role.setdefault(r, []).append((aid, ak))

    for r, us in units_by_role.items():
        as_ = arts_by_role.get(r) or []
        if len(us) == 1 and len(as_) == 1:
            cid, ck = us[0]
            aid, ak = as_[0]
            out.append((cid, aid, ck, ak))
    return out


def build_owners(timelines: list[tuple[str, list]]) -> dict:
    hero = load_hero_kebab_to_cid()
    art = load_art_kebab_to_aid()
    hero_roles = load_hero_roles()
    art_roles = load_art_roles()
    unit_to_arts: dict[str, list[str]] = defaultdict(list)
    art_to_unit: dict[str, str] = {}
    sources: list[dict] = []

    for fname, entries in timelines:
        for e in entries:
            if not isinstance(e, dict):
                continue
            chars = e.get("c") or []
            arts = e.get("a") or []
            new_c: list[tuple[str, str]] = []
            for c in chars:
                if not (isinstance(c, dict) and c.get("new") and c.get("id")):
                    continue
                ck = str(c["id"]).lower()
                cid = hero.get(ck)
                if cid:
                    new_c.append((cid, ck))
            new_a: list[tuple[str, str]] = []
            for a in arts:
                if not (isinstance(a, dict) and a.get("new") and a.get("id")):
                    continue
                ak = str(a["id"]).lower()
                aid = art.get(ak)
                if aid:
                    new_a.append((aid, ak))
            if not new_c or not new_a:
                continue
            for cid, aid, ck, ak in _candidate_pairs(
                new_c, new_a, hero_roles, art_roles
            ):
                if aid not in unit_to_arts[cid]:
                    unit_to_arts[cid].append(aid)
                # First timeline hit = first release → keep as owner.
                if aid not in art_to_unit:
                    art_to_unit[aid] = cid
                    sources.append({
                        "art": aid,
                        "unit": cid,
                        "art_kebab": ak,
                        "unit_kebab": ck,
                        "timeline": fname,
                    })

    return {
        "source": (
            "CeciliaBot.github.io data/timeline (*new* hero + *new* artifact; "
            "1:1 or unique class match, no cross-class)"
        ),
        "unit_to_arts": dict(sorted(unit_to_arts.items())),
        "art_to_unit": dict(sorted(art_to_unit.items())),
        "pairs": sources,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--offline", action="store_true",
        help="Do not fetch; refuse if no existing file (safety)",
    )
    args = ap.parse_args()
    if not HEROES.exists() or not ARTS.exists():
        raise SystemExit("need data_external/HeroDatabase.json + Artifacts.json")

    if args.offline:
        if not OUT.exists():
            raise SystemExit("no cached artifact_owners.json and --offline set")
        print(f"offline — keeping {OUT}")
        return 0

    print("fetching CeciliaBot timeline …", flush=True)
    timelines = fetch_timeline_lists()
    owners = build_owners(timelines)
    OUT.write_text(json.dumps(owners, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    print(f"\nwrote {OUT}")
    print(f"  units with signature art: {len(owners['unit_to_arts'])}")
    print(f"  arts with owner: {len(owners['art_to_unit'])}")
    # spot checks
    for cid in ("c5175", "c5147", "c5128", "c5069"):
        print(f"  {cid} -> {owners['unit_to_arts'].get(cid)}")
    print(f"  art0223 owner -> {owners['art_to_unit'].get('art0223')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
