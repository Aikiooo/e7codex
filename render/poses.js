// Bake one static PNG per slug from site/assets/<slug>/ using spine-player 3.8 in
// headless Chrome. Output: site/assets/<slug>/pose.png. A card (`_1`) whose
// portrait has the game's child rigs `_2`/`_3` is baked as the composite (the
// layers are drawn above it at the same origin — docs/reference/
// portrait_children.md).
//
// Usage:
//   node render/poses.js                 # render every prepared slug
//   node render/poses.js c1001 c0002     # only these
//   node render/poses.js --force         # re-render even if pose.png exists
//   node render/poses.js --dsr 4         # force a fixed device scale factor
//
// Requires: puppeteer (already in package.json), and render/vendor/spine-player.{js,css}
// must exist (one-shot setup: see the fetch step in README).

const http = require("http");
const fs   = require("fs");
const fsp  = require("fs/promises");
const path = require("path");
const puppeteer = require("puppeteer");
const sharp = require("sharp");
const { ehideParamFor } = require("./slot_excludes");

const ROOT   = path.resolve(__dirname, "..");       // E7 Codex
const RENDER = __dirname;                          // render/
const SITE   = path.join(ROOT, "site");
const PORT  = 8742;

const TARGET_HEIGHT = 3120;    // pose.png height upper bound (px). The
                               // detail page displays the pose up to 78vh
                               // (~840 px on a 1080p screen, ~1684 px on a
                               // DPR=2 retina), and the hub card thumbnails
                               // are ~280 CSS px, so 3120 gives every view
                               // a clean downsample path.
// Earlier attempts here bumped puppeteer's deviceScaleFactor to "force a
// higher-resolution render". That was wrong: spine-player's WebGL canvas
// sets its backing buffer to `canvas.clientWidth` (CSS pixels) every
// frame in scene-renderer.js:9655-9659 — it does NOT multiply by DPR. So
// DSR only forced Chromium to bilinear-upscale a 600×780 spine render
// when capturing the screenshot. The picture looked higher-res but was
// just an upscale of a low-res draw. Render fidelity is now controlled
// by the CSS size of #stage in render/render.html (currently 6000×7800),
// which is the canvas's clientWidth/Height and therefore the real WebGL
// backing-buffer size. DSR stays at 1.
const RENDER_DSR    = 1;
// Some skeletons auto-frame with so much padding that the trimmed
// character is shorter than TARGET_HEIGHT even at full canvas size. We
// could lanczos-upscale to fill TARGET_HEIGHT, but the upscale bakes in
// blur. Better to save at native size and let the browser downsample
// from whatever we have.
const ENLARGE_PAST_NATIVE = false;

const MIME = {".html":"text/html",".js":"application/javascript",".css":"text/css",
              ".json":"application/json",".png":"image/png",".atlas":"text/plain"};

function makeServer() {
  return http.createServer((req, res) => {
    let url = decodeURIComponent(req.url.split("?")[0]);
    if (url === "/") url = "/render/render.html";
    const fp = path.normalize(path.join(ROOT, url));
    if (!fp.startsWith(ROOT) || !fs.existsSync(fp) || fs.statSync(fp).isDirectory()) {
      res.writeHead(404); return res.end("404 " + url);
    }
    res.writeHead(200, { "Content-Type": MIME[path.extname(fp).toLowerCase()] || "application/octet-stream",
                         "Access-Control-Allow-Origin": "*" });
    fs.createReadStream(fp).pipe(res);
  });
}

function listSlugs() {
  const dir = path.join(SITE, "assets");
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir).filter(s => {
    const d = path.join(dir, s);
    return fs.statSync(d).isDirectory()
        && fs.existsSync(path.join(d, s + ".json"))
        && fs.existsSync(path.join(d, s + ".atlas"))
        && fs.existsSync(path.join(d, s + ".png"));
  });
}

// Portrait FRONT layers of a card: the game builds a portrait as base `<id>` +
// children `<id>_1 .. <id>_3`, all at the same origin, stopping at the first
// missing index (docs/reference/portrait_children.md). The card here is the
// `_1` rig, so its `_2`/`_3` siblings are drawn above it and baked into the
// same pose/thumb. Mirrors pipeline/indexing/slugs.py:portrait_layers — the
// build emits them on the unit as `layers[]`.
const MAX_PORTRAIT_CHILDREN = 3;
function portraitLayers(slug) {
  if (!slug.endsWith("_1")) return [];
  const base = slug.slice(0, -2);
  if (!hasRig(base)) return [];
  const out = [];
  for (let i = 2; i <= MAX_PORTRAIT_CHILDREN; i++) {
    const child = `${base}_${i}`;
    if (!hasRig(child)) break;
    out.push(child);
  }
  return out;
}

function isPortraitLayer(slug) {
  const m = /^(.+)_([0-9]+)$/.exec(slug);
  return !!m && Number(m[2]) >= 2 && portraitLayers(`${m[1]}_1`).includes(slug);
}

function hasRig(slug) {
  const d = path.join(SITE, "assets", slug);
  return fs.existsSync(path.join(d, slug + ".json"))
      && fs.existsSync(path.join(d, slug + ".atlas"))
      && fs.existsSync(path.join(d, slug + ".png"));
}

// Alpha (0-255) up to which a pixel is not seen: 20 is 8 % opacity. A rig's soft
// glow fades out over thousands of such pixels; trimmed at alpha 0 they set the
// frame, and the character ends up tiny in the middle (c2046_s01, c2049, npc1176).
const INVISIBLE_ALPHA = 20;

/** Crop box of the pixels above INVISIBLE_ALPHA, or null for a blank picture. */
async function visibleBox(png) {
  const { data, info } = await sharp(png).ensureAlpha().extractChannel(3).raw()
    .toBuffer({ resolveWithObject: true });
  const { width: w, height: h } = info;
  let l = w, t = h, r = -1, b = -1;
  for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) {
    if (data[i] <= INVISIBLE_ALPHA) continue;
    if (x < l) l = x;
    if (x > r) r = x;
    if (y < t) t = y;
    b = y;
  }
  return r < 0 ? null : { left: l, top: t, width: r - l + 1, height: b - t + 1 };
}

// trimAndResize: returns {buf, trimmedHeight} so the caller can decide whether
// the source was big enough to downscale into TARGET_HEIGHT or whether a
// higher-DSR re-render is needed.
async function trimAndResize(raw) {
  const box = await visibleBox(raw);
  if (!box) throw new Error("blank picture, pose.png left as it was");
  const trimmed = await sharp(raw).extract(box).png().toBuffer();
  const buf     = await sharp(trimmed)
    .resize({ height: TARGET_HEIGHT, fit: "inside",
             withoutEnlargement: !ENLARGE_PAST_NATIVE })
    .png()
    .toBuffer();
  return { buf, trimmedHeight: box.height };
}

async function captureAt(page, slug, _dsrIgnored) {
  // Puppeteer viewport must be at least as big as the stage CSS so the
  // canvas isn't constrained by the viewport. The stage in render/render.html
  // is 4800×6240; we give the viewport a little headroom for body padding.
  await page.setViewport({ width: 4900, height: 6340, deviceScaleFactor: RENDER_DSR });
  // Permanently-excluded slots (site/data/slot_excludes.json) ride the
  // render.html ?ehide= param so they're stripped before the auto-fit
  // viewport is computed — keeps a far-off junk slot from blowing up the
  // pose bounds (e.g. c6050's blood-drop slot "155").
  const ehide = ehideParamFor(slug);
  // Portrait layers ride the render as ?portrait=<card>,<layer>… and are
  // composited above the card at the same origin (see portraitLayers above).
  const layers = portraitLayers(slug);
  const url = `http://localhost:${PORT}/render/render.html?slug=${encodeURIComponent(slug)}`
            + (layers.length ? `&portrait=${layers.map(encodeURIComponent).join(",")}` : "")
            + (ehide ? `&ehide=${ehide}` : "");
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => window.__renderState && (window.__renderState.ready || window.__renderState.error),
    { timeout: 30000 }
  );
  const result = await page.evaluate(() => window.__renderState);
  if (result.error) throw new Error(result.error);
  await new Promise(r => setTimeout(r, 120));
  // #stage is the stack: the card's canvas plus one per portrait layer. An
  // element screenshot of the stack composites them in DOM order (the same
  // source-over the game gets from addChild).
  const stage = await page.$("#stage");
  if (!stage) throw new Error("no #stage");
  const raw = await stage.screenshot({ omitBackground: true });
  return { raw, result, layers };
}

// Single-pass pipeline. Now that the stage CSS is large (6000×7800), the
// spine-player canvas backing buffer is large directly — no DSR escalation
// trick. We screenshot the canvas at DSR=1, trim to silhouette, and resize
// down to TARGET_HEIGHT when the trimmed source is taller.
async function renderOne(page, slug, _forcedDsrIgnored) {
  const { raw, result, layers } = await captureAt(page, slug);
  const { buf, trimmedHeight } = await trimAndResize(raw);
  await fsp.writeFile(path.join(SITE, "assets", slug, "pose.png"), buf);
  return { anims: result.anims.length, skins: result.skins.length,
           dsr: RENDER_DSR, srcH: trimmedHeight, bounds: result.bounds, layers };
}

(async () => {
  const args  = process.argv.slice(2);
  const force = args.includes("--force");
  let forcedDsr = 0;
  const dsrIdx = args.indexOf("--dsr");
  if (dsrIdx >= 0) forcedDsr = parseInt(args[dsrIdx + 1], 10);
  const onlySlugs = args.filter((a, i) => !a.startsWith("--") && args[i-1] !== "--dsr");
  const slugs = (onlySlugs.length ? onlySlugs : listSlugs())
    .filter(s => force || !fs.existsSync(path.join(SITE, "assets", s, "pose.png")))
    // A portrait layer (`X_2`/`X_3` of a card `X_1`) is never shown on its own:
    // it is baked into the card's composite. FX-only layers (c2188_3) have no
    // finite bounds and cannot be rendered alone, so skip them.
    .filter(s => !isPortraitLayer(s));

  if (!slugs.length) { console.log("nothing to render."); process.exit(0); }
  if (!fs.existsSync(path.join(RENDER, "vendor", "spine-player.js"))) {
    console.error("missing render/vendor/spine-player.js — see README for the one-shot fetch."); process.exit(2);
  }

  const server = makeServer();
  await new Promise(r => server.listen(PORT, r));
  const browser = await puppeteer.launch({ headless: "new" });
  const page    = await browser.newPage();

  let ok = 0, fail = 0;
  for (const slug of slugs) {
    try {
      const info = await renderOne(page, slug, forcedDsr);
      ok++;
      const b = info.bounds;
      const boundsStr = b ? ` bounds=${Math.round(b.w)}x${Math.round(b.h)}` : " bounds=none";
      const layerStr = info.layers.length ? ` layers=${info.layers.join("+")}` : "";
      console.log(`[ok]   ${slug}  anims=${info.anims} skins=${info.skins}` +
                  `  dsr=${info.dsr} srcH=${info.srcH}${boundsStr}${layerStr}`);
    } catch (e) {
      fail++; console.log(`[fail] ${slug}: ${e.message}`);
    }
  }
  console.log(`\n[summary] ${ok} ok · ${fail} failed · ${slugs.length} total`);
  await browser.close(); server.close();
  process.exit(fail ? 1 : 0);
})();
