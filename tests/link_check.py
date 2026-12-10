"""Check that every relative markdown link in the agent-facing docs resolves.

Scope: AGENTS.md, README.md, docs/**/*.md (history/ excluded — those are frozen
narratives written with their own paths), .claude/**/*.md.

Only relative links are checked (http(s)/mailto/#anchors are skipped). Code
spans are ignored so an example path in backticks does not count as a link.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TARGETS = ["AGENTS.md", "README.md"]

LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"```.*?```", re.S)
INLINE_CODE = re.compile(r"`[^`\n]*`")


def collect() -> list[Path]:
    files = [REPO / t for t in TARGETS]
    files += sorted((REPO / "docs").rglob("*.md"))
    files += sorted((REPO / ".claude").rglob("*.md"))
    out = []
    for f in files:
        if "docs/history" in f.as_posix():
            continue
        if f.exists():
            out.append(f)
    return out


def main() -> int:
    bad = []
    checked = 0
    files = collect()
    for f in files:
        text = f.read_text(encoding="utf-8")
        text = FENCE.sub("", text)
        text = INLINE_CODE.sub("", text)
        for lineno, line in enumerate(text.splitlines(), 1):
            for _label, target in LINK.findall(line):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path = target.split("#", 1)[0]
                if not path:
                    continue
                checked += 1
                dest = (f.parent / path).resolve()
                if not dest.exists():
                    bad.append((f.relative_to(REPO).as_posix(), lineno, target))
    print(f"link check: {checked} relative link(s) in {len(files)} file(s)")
    for f, ln, t in bad:
        print(f"  MISSING {f}:{ln} -> {t}")
    print("OK — every relative link resolves" if not bad else f"{len(bad)} broken link(s)")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
