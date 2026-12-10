"""The one private roster: a unit's or an artifact's MANUAL state, in one place.

`data_external/roster.json` (never mirrored — `ops/mirror_exclude.txt`) carries
every hand-maintained status that used to be scattered over `indexing/tables.py`
(`MANUAL_NAMES`, `MANUAL_ARTIFACTS`, `UNRELEASED_ARTIFACTS`, `ANNOUNCED`,
`SIGNATURE_ARTIFACTS`) and `names.py` (`NAMELESS_PUBLIC`, `ANNOUNCED_UNKNOWN`,
`MANUAL_UNRELEASED`). Those names survive as thin aliases over this loader, so
every consumer keeps reading the same structures — see
docs/reference/roster.md for the schema, the field meanings and the lifecycle.

    {"version": 1,
     "units":     {"c####": {...entry...}},
     "artifacts": {"art####": {...entry...}}}

An entry's only required field is `status`:

  held       withheld from the public site (DMCA guard); built locally, never
             published.
  announced  public, pre-banner: the ANNOUNCED badge, `new` cleared. Optional
             `release` (YYYY-MM-DD — the badge clears on/after that date) and
             `video` (official kit/preview URL).
  released   normal public content. A unit that only needs a `name` or a
             `signature` list is `released`.

Optional per unit: `name` (manual display name, art shipped ahead of the name
data), `signature` (art#### list — its exclusive/signature artifact),
`nameless_public` (a nameless player-DB row that is already public under another
slug), `announced_placeholder` (an "Unknown Hero" placeholder the owner confirmed
as officially announced — requires status `announced`), `note` (why the entry
exists, short, the old inline comment).
Optional per artifact: `name`, `rarity`, `role`, plus the same `release` /
`video` / `note`.

FAIL CLOSED on purpose: a missing or invalid roster raises `RosterError` instead
of returning an empty one — an empty roster silently unholds every announced
unit, which is the exact failure this file exists to prevent. `load_roster()`
returns an empty roster only when the environment variable
`E7_ROSTER_OPTIONAL=1` is set (a keyless public-mirror checkout, which ships no
`data_external/` at all).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = REPO_ROOT / "data_external" / "roster.json"
ROSTER_VERSION = 1
OPTIONAL_ENV = "E7_ROSTER_OPTIONAL"

STATUS_HELD = "held"
STATUS_ANNOUNCED = "announced"
STATUS_RELEASED = "released"
STATUSES = frozenset({STATUS_HELD, STATUS_ANNOUNCED, STATUS_RELEASED})

# A unit key is a portrait slug (c1001, c2188_s01, c7016_1) — the shape every
# `ANNOUNCED` / `MANUAL_NAMES` / `MANUAL_UNRELEASED` key used. An artifact key
# is its art#### id.
UNIT_KEY_RE = re.compile(r"^c\d{4}(?:_[a-z0-9]+)*$")
ARTIFACT_KEY_RE = re.compile(r"^art\d{4}$")


class RosterError(RuntimeError):
    """The roster is missing or invalid — never downgrade this to an empty one."""


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    """json `object_pairs_hook`: a repeated key is a typo, not a merge.

    `json.loads` would silently keep the last value; a duplicate here almost
    always means an entry was pasted twice (possibly with a different status)."""
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise RosterError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _validate(raw: object, path: Path) -> dict:
    """Check the shape and the statuses; return the roster data."""
    if not isinstance(raw, dict):
        raise RosterError(f"{path}: top level must be an object")
    version = raw.get("version")
    if version != ROSTER_VERSION:
        raise RosterError(f"{path}: unsupported version {version!r} "
                          f"(expected {ROSTER_VERSION})")
    for section, key_re, shape in (
        ("units", UNIT_KEY_RE, "c####[_suffix]"),
        ("artifacts", ARTIFACT_KEY_RE, "art####"),
    ):
        entries = raw.get(section)
        if entries is None:
            continue
        if not isinstance(entries, dict):
            raise RosterError(f"{path}: `{section}` must be an object")
        for key, rec in entries.items():
            where = f"{path}: {section}[{key!r}]"
            if not key_re.match(key):
                raise RosterError(f"{where}: bad key shape (expected {shape})")
            if not isinstance(rec, dict):
                raise RosterError(f"{where}: entry must be an object")
            status = rec.get("status")
            if status not in STATUSES:
                raise RosterError(
                    f"{where}: unknown status {status!r} "
                    f"(expected one of {', '.join(sorted(STATUSES))})")
            if rec.get("announced_placeholder") and status != STATUS_ANNOUNCED:
                raise RosterError(
                    f"{where}: announced_placeholder needs status "
                    f"{STATUS_ANNOUNCED!r} (got {status!r})")
    return raw


class Roster:
    """Typed readers over one loaded roster.

    Each accessor rebuilds EXACTLY the structure the old hand tables had, so
    callers are untouched: a dict for the name/metadata maps, a set for the hold
    lists, `{key: {release, video}}` for the announced ledger."""

    def __init__(self, data: dict, *, source: Path | None = None):
        self._data = data
        self.source = source

    def _entries(self, section: str) -> dict[str, dict]:
        return self._data.get(section) or {}

    # ── the manual name/metadata maps (indexing/tables.py, indexing/sources.py) ──
    def manual_names(self) -> dict[str, dict]:
        """c-slug -> {"name"} (MANUAL_NAMES). Only the name: the in-game DB
        metadata wins for rarity/attribute/role."""
        return {slug: {"name": rec["name"]}
                for slug, rec in self._entries("units").items() if "name" in rec}

    def manual_artifacts(self) -> dict[str, dict]:
        """art#### -> {name, rarity, role} (MANUAL_ARTIFACTS), present fields only."""
        out: dict[str, dict] = {}
        for aid, rec in self._entries("artifacts").items():
            if "name" not in rec:
                continue
            out[aid] = {k: rec[k] for k in ("name", "rarity", "role") if k in rec}
        return out

    # ── the hold lists (pipeline/names.py, indexing/artifacts.py) ──────────────
    def unreleased_artifacts(self) -> set[str]:
        """art#### ids to withhold (UNRELEASED_ARTIFACTS)."""
        return {aid for aid, rec in self._entries("artifacts").items()
                if rec["status"] == STATUS_HELD}

    def manual_unreleased(self) -> set[str]:
        """Announced-but-unreleased units held by hand (MANUAL_UNRELEASED)."""
        return {slug for slug, rec in self._entries("units").items()
                if rec["status"] == STATUS_HELD}

    # ── the announced ledger (indexing/flags.py) ──────────────────────────────
    def announced(self) -> dict[str, dict]:
        """unit/artifact key -> {release?, video?} (ANNOUNCED).

        `{}` is a valid entry (announced, no date yet), so the caller must test
        for None rather than truthiness — it already does."""
        out: dict[str, dict] = {}
        for section in ("units", "artifacts"):
            for key, rec in self._entries(section).items():
                if rec["status"] != STATUS_ANNOUNCED:
                    continue
                out[key] = {k: rec[k] for k in ("release", "video") if rec.get(k)}
        return out

    # ── signature artifacts, nameless rows (indexing/artifacts.py, names.py) ───
    def signature_artifacts(self) -> dict[str, list[str]]:
        """c-slug -> [art####] (SIGNATURE_ARTIFACTS): the unit's signature art."""
        return {slug: list(rec["signature"])
                for slug, rec in self._entries("units").items()
                if rec.get("signature")}

    def nameless_public(self) -> set[str]:
        """Nameless player-DB rows that are already public (NAMELESS_PUBLIC)."""
        return {slug for slug, rec in self._entries("units").items()
                if rec.get("nameless_public")}

    def announced_unknown(self) -> set[str]:
        """'Unknown Hero' placeholder rows the owner confirmed as announced."""
        return {slug for slug, rec in self._entries("units").items()
                if rec.get("announced_placeholder")}


def load_roster(path: Path | str | None = None) -> Roster:
    """Load and validate `data_external/roster.json` (default) -> Roster.

    Raises RosterError when the file is missing, unreadable, not JSON, or fails
    validation — a missing roster must never silently unhold anything. The one
    exception is a keyless public-mirror checkout, which ships no
    `data_external/` at all: with `E7_ROSTER_OPTIONAL=1` set, a missing file is
    an empty roster. An INVALID file still raises there: the opt-out covers
    "not shipped", not "broken".
    """
    p = Path(path) if path is not None else DEFAULT_PATH
    if not p.is_file():
        if os.environ.get(OPTIONAL_ENV) == "1":
            return Roster({"version": ROSTER_VERSION, "units": {},
                           "artifacts": {}}, source=p)
        raise RosterError(
            f"missing {p} — the roster is required (fail closed: a missing "
            f"roster must never silently unhold a unit). Set {OPTIONAL_ENV}=1 "
            f"only on a public-mirror checkout that ships no data_external/.")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise RosterError(f"{p}: cannot read — {exc}") from exc
    try:
        raw = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except RosterError as exc:
        raise RosterError(f"{p}: {exc}") from None
    except json.JSONDecodeError as exc:
        raise RosterError(f"{p}: invalid JSON — {exc}") from exc
    return Roster(_validate(raw, p), source=p)
