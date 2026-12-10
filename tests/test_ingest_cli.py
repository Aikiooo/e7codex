"""The retired `data.pack` live source is gone from the ingest CLIs.

The client has shipped SSRA only since 2026-10-29, so the pack-reading path was
deleted: `sync.py` no longer offers `--from-datapack` (its old Stage 0) and
`extract_pack.py` no longer decrypts a game pack — it only swaps an
already-extracted tree in via `--from-tree`. Both refusals are cheap to undo by
accident (a re-added option, a stray default), so they are pinned here. Neither
run touches the dump: the refusal happens before any stage.

`private/ingest/` is not mirrored, so in the public mirror the subject is absent
and the module skips instead of collecting nothing.

    python -m pytest -q tests/test_ingest_cli.py
"""
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SYNC = REPO / "private" / "ingest" / "sync.py"
EXTRACT_PACK = REPO / "private" / "ingest" / "extract_pack.py"

pytestmark = pytest.mark.skipif(
    not (SYNC.is_file() and EXTRACT_PACK.is_file()),
    reason="private/ingest/ is not mirrored")


def _run(script: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *args],
                          cwd=str(REPO), capture_output=True, text=True)


def test_sync_rejects_from_datapack():
    """argparse refuses the removed Stage 0 flag instead of silently syncing."""
    r = _run(SYNC, "--from-datapack")
    assert r.returncode == 2                       # argparse usage error, nothing ran
    assert "--from-datapack" in r.stderr
    assert "unrecognized arguments" in r.stderr


def test_extract_pack_without_from_tree_points_at_e7_update():
    """No --from-tree: exit with the pointer to the live SSRA path, not a traceback."""
    r = _run(EXTRACT_PACK)
    assert r.returncode == 1
    assert "--from-tree" in r.stderr
    assert "e7.py update" in r.stderr
