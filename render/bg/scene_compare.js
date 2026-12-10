// Per-slug A/B review harness for unifying the live-viewer "Hide scene*"
// toggle with the offline thumb-bake strip pipeline.
//
// For each slug, renders 4 PNGs into render/bg/_scene_compare/<slug>/:
//
//   current_thumb.png   = the hub thumb on disk today (copy of
//                         site/assets/<slug>/thumb.png; falls back to
//                         pose.png when no thumb is baked).
//   new_thumb.png       = re-rendered thumb with overrides.json strips
//                         appended (?thumb=1&ehide=...). Smart-trimmed.
//   current_viewer.png  = render.html?slug=X with NO strip — equivalent
//                         to what site/viewer.html shows at idle frame 0
//                         today (backdrop included).
//   new_viewer.png      = render.html?slug=X&thumb=1&ehide=... — what the
//                         viewer would show if shouldHide() were mirrored
//                         into it.
//
// No file under site/assets/ is touched. The harness only writes under
// render/bg/_scene_compare/.
//
// Usage (from the project root):
//   node render/bg/scene_compare.js                       # use overrides.json keyset
//   node render/bg/scene_compare.js --slugs c5128 c5175   # explicit slug list
//   node render/bg/scene_compare.js --list pilot.txt      # newline-separated file
//   node render/bg/scene_compare.js --force               # overwrite existing scratch outputs
//   node render/bg/scene_compare.js --target 1200         # output PNG height (default 800)
//
// Companion: render/bg/scene_compare_montage.py builds 4-column comparison sheets.

const http = require("http");
const fs   = require("fs");
const fsp  = require("fs/promises");
const path = require("path");
const puppeteer = require("puppeteer");
const sharp = require("sharp");

const ROOT   = path.resolve(__dirname, "..", "..");   // E7 Codex
const BGDIR  = __dirname;                             // render/bg
const SITE   = path.join(ROOT, "site");
const OUT    = path.join(BGDIR, "_scene_compare");
const PORT  = 8744;   // distinct from render_poses (8742) and render_thumbs (8743)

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

function loadOverrides() {
  const p = path.join(OUT, "overrides.json");
  if (!fs.existsSync(p)) return {};
  const raw = JSON.parse(fs.readFileSync(p, "utf-8"));
  const out = {};
  for (const k of Object.keys(raw)) {
    if (k.startsWith("_")) continue;            // skip _doc and similar metadata keys
    if (!Array.isArray(raw[k])) continue;
    out[k] = raw[k].filter(s => typeof s === "string" && s.length);
  }
  return out;
}

function buildEhideParam(patterns) {
  if (!patterns || !patterns.length) return "";
  return patterns.map(encodeURIComponent).join(",");
}

// Resize a raw PNG buffer to a target height (preserve aspect), no trim.
// Used for current_viewer / new_viewer — we want the player's natural
// auto-fit framing, not the aggressive thumb crop.
async function resizeOnly(buf, targetH) {
  return await sharp(buf).resize({ height: targetH, fit: "inside", withoutEnlargement: true }).png().toBuffer();
}

// sharp.trim to threshold:10 + resize. Mirrors render_thumbs.js's default
// trim. Skip the per-slug threshold table — this is for visual review at
// 800-ish px, not the production thumb pipeline.
async function trimAndResize(buf, targetH) {
  try {
    const trimmed = await sharp(buf).trim({ threshold: 10 }).toBuffer();
    return await sharp(trimmed).resize({ height: targetH, fit: "inside", withoutEnlargement: true }).png().toBuffer();
  } catch {
    return await resizeOnly(buf, targetH);
  }
}

async function captureRender(page, slug, ehideParam, thumbMode) {
  const url = new URL(`http://localhost:${PORT}/render/render.html`);
  url.searchParams.set("slug", slug);
  if (thumbMode) url.searchParams.set("thumb", "1");
  // ehide is comma-separated, each entry already encodeURIComponent'd above;
  // URLSearchParams would double-encode the commas, so append by hand.
  let finalUrl = url.toString();
  if (ehideParam) finalUrl += (finalUrl.includes("?") ? "&" : "?") + "ehide=" + ehideParam;

  await page.setViewport({ width: 4900, height: 6340, deviceScaleFactor: 1 });
  await page.goto(finalUrl, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => window.__renderState && (window.__renderState.ready || window.__renderState.error),
    { timeout: 60000 }
  );
  const state = await page.evaluate(() => window.__renderState);
  if (state.error) throw new Error(state.error);
  await new Promise(r => setTimeout(r, 120));
  const stage = await page.$("#stage canvas");
  if (!stage) throw new Error("no canvas in #stage");
  const raw = await stage.screenshot({ omitBackground: true });
  return { raw, state };
}

async function copyCurrentThumb(slug, destPath) {
  // Prefer thumb.png; fall back to pose.png; failing that, write nothing
  // and let the montage show the placeholder cell.
  const slugDir = path.join(SITE, "assets", slug);
  for (const name of ["thumb.png", "pose.png"]) {
    const src = path.join(slugDir, name);
    if (fs.existsSync(src)) {
      await fsp.copyFile(src, destPath);
      return name;
    }
  }
  return null;
}

async function renderSlug(page, slug, overrides, opts) {
  const slugOut = path.join(OUT, slug);
  await fsp.mkdir(slugOut, { recursive: true });

  const patterns   = overrides[slug] || [];
  const ehideParam = buildEhideParam(patterns);
  const targetH    = opts.targetH;

  // 1. current_thumb — copy from site/assets.
  const currentThumbPath = path.join(slugOut, "current_thumb.png");
  const sourceUsed = (opts.force || !fs.existsSync(currentThumbPath))
    ? await copyCurrentThumb(slug, currentThumbPath)
    : "(cached)";

  // 2. new_thumb — thumb-mode render with ehide patterns appended.
  const newThumbPath = path.join(slugOut, "new_thumb.png");
  if (opts.force || !fs.existsSync(newThumbPath)) {
    const { raw, state } = await captureRender(page, slug, ehideParam, true);
    const png = await trimAndResize(raw, targetH);
    await fsp.writeFile(newThumbPath, png);
    var newThumbHide = state.hideCount;
  }

  // 3. current_viewer — no strip. This is the wide auto-fit that includes
  // backdrop slots in the camera bounds (i.e. what viewer.html shows today
  // for slugs not in SCENE_SLOTS).
  const currentViewerPath = path.join(slugOut, "current_viewer.png");
  if (opts.force || !fs.existsSync(currentViewerPath)) {
    const { raw } = await captureRender(page, slug, "", false);
    const png = await resizeOnly(raw, targetH);
    await fsp.writeFile(currentViewerPath, png);
  }

  // 4. new_viewer — thumb-mode render (strips backdrop slots) but resize-only
  // so the framing reflects the auto-fit after stripping, not the post-trim
  // tight crop the thumb pipeline would do.
  const newViewerPath = path.join(slugOut, "new_viewer.png");
  if (opts.force || !fs.existsSync(newViewerPath)) {
    const { raw, state } = await captureRender(page, slug, ehideParam, true);
    const png = await resizeOnly(raw, targetH);
    await fsp.writeFile(newViewerPath, png);
    var newViewerHide = state.hideCount;
  }

  return {
    sourceUsed,
    hideCount: typeof newThumbHide === "number" ? newThumbHide
              : typeof newViewerHide === "number" ? newViewerHide : 0,
    patternCount: patterns.length,
  };
}

function readListFile(p) {
  return fs.readFileSync(p, "utf-8")
    .split(/\r?\n/)
    .map(s => s.trim())
    .filter(s => s && !s.startsWith("#"));
}

function parseArgs(argv) {
  const out = { slugs: [], list: null, force: false, targetH: 800 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--force") out.force = true;
    else if (a === "--list") out.list = argv[++i];
    else if (a === "--slugs") {
      while (i + 1 < argv.length && !argv[i + 1].startsWith("--")) out.slugs.push(argv[++i]);
    }
    else if (a === "--target") out.targetH = parseInt(argv[++i], 10) || 800;
    else if (!a.startsWith("--")) out.slugs.push(a);
  }
  return out;
}

(async () => {
  const opts = parseArgs(process.argv.slice(2));
  const overrides = loadOverrides();

  let slugs = opts.slugs;
  if (opts.list) slugs = slugs.concat(readListFile(opts.list));
  if (!slugs.length) slugs = Object.keys(overrides);
  slugs = Array.from(new Set(slugs));

  if (!slugs.length) {
    console.log("no slugs to render. Provide --slugs / --list, or add entries to render/bg/_scene_compare/overrides.json.");
    process.exit(0);
  }

  // Sanity-check staging — silently drop slugs without a Spine JSON so the
  // user can pass an aspirational list without bash-filtering it themselves.
  const staged = [];
  const missing = [];
  for (const s of slugs) {
    if (fs.existsSync(path.join(SITE, "assets", s, s + ".json"))) staged.push(s);
    else missing.push(s);
  }
  if (missing.length) console.log(`[skip] not staged in site/assets: ${missing.join(", ")}`);
  if (!staged.length) { console.log("nothing to render."); process.exit(0); }

  if (!fs.existsSync(path.join(TOOLS, "spine-player.js"))) {
    console.error("missing render/vendor/spine-player.js"); process.exit(2);
  }

  await fsp.mkdir(OUT, { recursive: true });
  const server = makeServer();
  await new Promise(r => server.listen(PORT, r));
  const browser = await puppeteer.launch({ headless: "new" });
  const page    = await browser.newPage();

  let ok = 0, fail = 0;
  for (const slug of staged) {
    try {
      const info = await renderSlug(page, slug, overrides, opts);
      ok++;
      console.log(`[ok]   ${slug}  patterns=${info.patternCount} hide=${info.hideCount} src=${info.sourceUsed || "(missing)"}`);
    } catch (e) {
      fail++;
      console.log(`[fail] ${slug}: ${e.message}`);
    }
  }
  console.log(`\n[summary] ${ok} ok · ${fail} failed · ${staged.length} attempted`);
  await browser.close(); server.close();
  process.exit(fail ? 1 : 0);
})();
