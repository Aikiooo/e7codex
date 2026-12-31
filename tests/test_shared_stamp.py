"""Pages load shared.js with its content hash in the URL.

Cloudflare's zone setting overrides `site/_headers` and lets browsers keep .js for
4 h, so without the stamp a returning visitor runs a new page with an old shared.js.
After editing shared.js, put the hash this test prints in the three pages."""
import hashlib
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"


@pytest.mark.parametrize("page", ["index.html", "viewer.html", "assets.html"])
def test_shared_js_stamp(page):
    data = (SITE / "shared.js").read_bytes().replace(b"\r\n", b"\n")
    want = hashlib.sha256(data).hexdigest()[:8]
    got = re.findall(r'<script src="shared\.js\?v=(\w+)"></script>', (SITE / page).read_text(encoding="utf-8"))
    assert got == [want], f'{page}: use <script src="shared.js?v={want}"></script>'
