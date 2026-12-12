// assets.js — the Assets explorer (site/assets.html).
//
// Same shape as the 7ds-codex Assets page, rebuilt for a static host: no
// server, so everything comes from the JSON catalog `pipeline/assets_catalog.py`
// writes under data/assets/ (contract: docs/reference/assets_page.md). The URL
// carries the whole view (cat, q, type, patch, size, sort, t, bg, id), so Back,
// Forward and a copied link restore it exactly.
//
// Plain script, no build step, no framework. The page is windowed: only the
// rows on screen are in the DOM, and every tile reserves its image box before
// the bytes arrive (a fixed square) so the grid never shifts while loading.
"use strict";
(() => {
  const CATALOG = "data/assets/";
  // The default view is the NEWEST pack (resolved in boot, which rewrites the
  // URL to the concrete pack id). "Any pack" is an explicit choice and stays in
  // the URL as `patch=all`, so Back and a copied link restore it.
  const DEFAULT = {
    cat: "", q: "", owner: "", type: "all", patch: "newest", change: "both",
    size: "all", sort: "name", t: "m", bg: "checker", id: "",
  };
  const TILE_TARGET = { s: 96, m: 148, l: 208 };
  const CAPTION = { s: 40, m: 46, l: 50 };
  const GAP = 10;
  const SECTION_H = 30;
  const SORTS = { name: "Name A–Z", patch: "Newest pack first", size: "Largest first" };
  const SIZES = { all: "Any size", small: "Small (≤ 64 px)", medium: "Medium (≤ 256 px)", large: "Large (> 256 px)" };
  const BACKGROUNDS = { checker: "Checker", dark: "Dark", light: "Light" };
  const TILES = { s: "S", m: "M", l: "L" };
  // The pack filter's two views: files the pack ADDED (proof, `first_pack`) and
  // files whose own raw source the pack CHANGED (`patch-<pack>-modified.json`).
  // They are two toggles, both on by default (`both`); at least one stays on.
  const CHANGES = { new: "New", modified: "Modified" };
  const CHANGE_VALUES = ["both", "new", "modified"];
  const changeHas = (key) => view.change === "both" || view.change === key;
  const TYPE_ALL = "all";
  const SUGGEST_MAX = 8;

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const number = new Intl.NumberFormat("en-US");
  const fmt = (n) => (typeof n === "number" && isFinite(n) ? number.format(n) : "—");
  const bytes = (n) => {
    if (typeof n !== "number" || !isFinite(n)) return "—";
    const units = ["B", "KB", "MB", "GB"];
    let v = n, u = 0;
    while (v >= 1024 && u < units.length - 1) { v /= 1024; u += 1; }
    return u === 0 ? `${v} B` : `${v.toFixed(v < 10 ? 1 : 0)} ${units[u]}`;
  };
  const pixels = (w, h) => (w && h ? `${fmt(w)} × ${fmt(h)}` : "—");
  const packKey = (pack) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})(?:_(\d+))?$/.exec(pack || "");
    return m ? (+m[1]) * 1e6 + (+m[2]) * 1e4 + (+m[3]) * 100 + (+(m[4] || 0)) : 0;
  };
  const sizeBucket = (item) => {
    if (!item.width || !item.height) return null;
    const side = Math.max(item.width, item.height);
    return side <= 64 ? "small" : side <= 256 ? "medium" : "large";
  };
  const stem = (path) => (path || "").split("/").pop().replace(/\.[^.]+$/, "");

  // ── URL state ────────────────────────────────────────────────────────────
  // `patch` is a pack id, `all` ("Any pack"), `unknown` ("No pack recorded") or
  // the `newest` placeholder — no param at all, what the retired
  // `#/updates/packs` redirect passes (`latest`), and a pack the catalog no
  // longer lists all resolve to the newest pack in boot(). `change` picks the
  // pack filter's view.
  function readView() {
    const p = new URLSearchParams(location.search);
    const pick = (key, options) => {
      const value = p.get(key);
      return value && options.includes(value) ? value : DEFAULT[key];
    };
    // An explicit `patch=` always wins (including `patch=all` and `patch=`).
    const patch = !p.has("patch") ? DEFAULT.patch : (p.get("patch") || "all");
    return {
      cat: p.get("cat") || "",
      q: p.get("q") || "",
      owner: p.get("owner") || "",
      type: p.get("type") || TYPE_ALL,
      patch,
      change: pick("change", CHANGE_VALUES),
      size: pick("size", ["small", "medium", "large"]),
      sort: pick("sort", Object.keys(SORTS)),
      t: pick("t", Object.keys(TILES)),
      bg: pick("bg", Object.keys(BACKGROUNDS)),
      id: p.get("id") || "",
    };
  }

  function writeView(patch, replace) {
    const p = new URLSearchParams(location.search);
    for (const [key, value] of Object.entries(patch)) {
      if (value == null || value === "" || value === DEFAULT[key]) p.delete(key);
      else p.set(key, String(value));
    }
    const query = p.toString();
    const url = `${location.pathname}${query ? `?${query}` : ""}`;
    if (replace) history.replaceState(null, "", url);
    else history.pushState(null, "", url);
    return readView();
  }

  // The pack the grid is really filtered on. "newest"/"latest" (the default
  // placeholder before boot() resolves it) and an empty catalog behave like
  // "all" — never like a pack id that matches nothing.
  function scopePack() {
    const pack = view.patch;
    if (!pack || pack === "newest" || pack === "latest") return "all";
    return pack;
  }

  // ── catalog data ─────────────────────────────────────────────────────────
  const jsonCache = new Map();
  function getJson(file) {
    if (!jsonCache.has(file)) {
      jsonCache.set(file, fetch(CATALOG + file, { cache: "no-cache" })
        .then((response) => {
          if (!response.ok) throw new Error(`${file}: HTTP ${response.status}`);
          return response.json();
        }));
    }
    return jsonCache.get(file);
  }

  let index = null;
  let items = [];            // every item of the current category scope
  let ordered = [];          // filtered + sorted, the grid's order
  let searchRows = null;     // flattened [id, name, asset_name, shard, owner] rows
  let searchIds = null;      // Set of ids matching the current query
  let owners = null;         // owners.json rows, for the suggestions
  let suggestions = [];      // the owner rows the dropdown is showing
  let suggestActive = -1;    // -1: nothing picked with the arrows yet
  let expanded = new Set();
  let rows = [];
  let gridTotal = 0;
  let columns = 4;
  let tileWidth = 148;
  let rowHeight = 198;
  let focusIndex = -1;
  let renderQueued = false;
  let loadToken = 0;
  let modifiedSet = null;    // Set of ids in the current Modified scope
  const modifiedCache = new Map();   // patch file -> Set of ids

  // ── file URLs — one place, because the site serves from three roots ──────
  // Pages (relative), R2 under assets.e7codex.com (spines/combat), R2 voice and
  // the flattened illust/ bucket. shared.js already owns those roots.
  function fileUrl(item) {
    if (!item || !item.path) return null;
    if (item.path.startsWith("voice/")) return `${E7.voiceBase}/${item.path.slice(6)}`;
    if (item.cdn) return `${E7.CDN}/${item.cdn}`;
    // Decoded game images (Game files/…): R2 only, under raw/ (r2_raw_files.txt).
    if (item.path.startsWith("raw/")) return `${E7.CDN}/${item.path}`;
    // R2 holds only what ops/deploy.ps1 puts in r2_files.txt: the rig files
    // <slug>/<slug>.{json,atlas,png} and everything under <slug>/combat/.
    // Faces, poses, stills, thumbs, frames, wallpapers… are on Pages.
    const rel = item.path.replace(/^assets\//, "");
    if (/^([^/]+)\/(?:combat\/.+|\1\.(?:json|atlas|png))$/.test(rel)) return `${E7.spineBase}/${rel}`;
    return item.path;
  }
  function previewUrl(item) {
    if (!item) return null;
    if (item.preview) return fileUrl({ path: item.preview });
    return item.type === "texture" ? fileUrl(item) : null;
  }

  // ── tree ─────────────────────────────────────────────────────────────────
  function treeRows() {
    const out = [];
    const walk = (nodes, depth) => {
      for (const node of nodes) {
        const open = expanded.has(node.path);
        out.push({ node, depth, open });
        if (open && node.children.length) walk(node.children, depth + 1);
      }
    };
    walk(index.tree, 0);
    return out;
  }

  // Leaf-category counts for the current pack + New/Modified scope (index.json,
  // pipeline/assets_catalog.py), or null for the whole catalogue ("Any pack"
  // with New on, or an index that predates the counts).
  function scopeCounts() {
    const pack = scopePack();
    const scope = index.scope_by_category || {};
    if (pack === "all") return view.change === "modified" ? scope.modified_any || null : null;
    if (pack === "unknown") return view.change === "modified" ? {} : scope.unknown || null;
    const entry = packEntries().find((row) => row.pack === pack);
    return entry && entry.by_category ? entry.by_category[view.change] || {} : null;
  }

  function countFor(counts, path, fallback) {
    if (!counts) return fallback;
    let n = 0;
    for (const [cat, count] of Object.entries(counts)) {
      if (!path || cat === path || cat.startsWith(`${path}/`)) n += count;
    }
    return n;
  }

  function renderTree() {
    const tree = $("a-tree");
    tree.textContent = "";
    const counts = scopeCounts();
    const total = countFor(counts, "", index.counts.entries);
    const head = el("div", "atree-head");
    head.append(el("span", null, "Categories"), el("span", "atree-total", fmt(total)));
    tree.append(head);

    const all = el("div", "atree-row");
    all.setAttribute("role", "treeitem");
    all.tabIndex = 0;
    all.dataset.path = "";
    all.setAttribute("aria-level", "1");
    all.setAttribute("aria-selected", String(view.cat === ""));
    all.setAttribute("aria-label", `All assets, ${fmt(total)}`);
    all.append(el("span", "atree-toggle"), el("span", "atree-name", "All assets"),
      el("span", "atree-count", fmt(total)));
    if (view.cat === "") all.classList.add("selected");
    all.addEventListener("click", () => selectCategory(""));
    tree.append(all);

    for (const row of treeRows()) {
      const node = row.node;
      const line = el("div", "atree-row");
      line.setAttribute("role", "treeitem");
      line.setAttribute("aria-level", String(row.depth + 2));
      line.setAttribute("aria-selected", String(view.cat === node.path));
      line.setAttribute("aria-expanded", String(row.open));
      line.dataset.path = node.path;
      line.tabIndex = -1;
      line.style.paddingLeft = `${8 + row.depth * 14}px`;
      line.title = node.path;
      if (view.cat === node.path) line.classList.add("selected");
      const toggle = el("button", "atree-toggle");
      toggle.type = "button";
      toggle.tabIndex = -1;
      toggle.setAttribute("aria-label", `${row.open ? "Collapse" : "Expand"} ${node.name}`);
      toggle.append(el("span", null, "›"));
      if (!node.children.length) toggle.style.visibility = "hidden";
      toggle.addEventListener("click", (event) => {
        event.stopPropagation();
        if (expanded.has(node.path)) expanded.delete(node.path); else expanded.add(node.path);
        renderTree();
      });
      const count = countFor(counts, node.path, node.count);
      if (!count) line.classList.add("zero");
      line.append(toggle, el("span", "atree-name", node.name), el("span", "atree-count", fmt(count)));
      line.addEventListener("click", () => selectCategory(node.path));
      tree.append(line);
    }
  }

  function selectCategory(path) {
    closeTree();
    setView({ cat: path || null, id: null });
  }

  // ── toolbar ──────────────────────────────────────────────────────────────
  function renderToolbar() {
    const type = $("a-type");
    type.textContent = "";
    type.append(new Option("All types", TYPE_ALL));
    for (const [key, count] of Object.entries(index.counts.by_type).sort((a, b) => b[1] - a[1])) {
      type.append(new Option(`${key} (${number.format(count)})`, key));
    }
    type.value = view.type;
    type.onchange = () => setView({ type: type.value === TYPE_ALL ? null : type.value, id: null });

    const pack = $("a-pack");
    pack.textContent = "";
    pack.append(new Option("Any pack", "all"));
    // Both counts, because the Change strip below decides which one the grid
    // filters on: "new" is proven (first_pack), "modified" is the changed list.
    for (const entry of [...index.patches].sort((a, b) => packKey(b.pack) - packKey(a.pack))) {
      pack.append(new Option(
        `${entry.pack} · new ${number.format(entry.count)} · modified ${number.format(entry.modified || 0)}`,
        entry.pack));
    }
    pack.append(new Option("No pack recorded", "unknown"));
    pack.value = view.patch;
    // "Any pack" is an explicit choice now (the default is the newest pack), so
    // it is written to the URL as `patch=all` and Back/copied links restore it.
    pack.onchange = () => setView({ patch: pack.value, id: null });

    const size = $("a-size");
    size.textContent = "";
    for (const [key, label] of Object.entries(SIZES)) size.append(new Option(label, key));
    size.value = view.size;
    size.onchange = () => setView({ size: size.value === "all" ? null : size.value, id: null });

    const sort = $("a-sort");
    sort.textContent = "";
    for (const [key, label] of Object.entries(SORTS)) sort.append(new Option(label, key));
    sort.value = view.sort;
    sort.onchange = () => setView({ sort: sort.value === "name" ? null : sort.value, id: null });

    for (const [id, options, param] of [["a-tiles", TILES, "t"], ["a-bgs", BACKGROUNDS, "bg"]]) {
      const strip = $(id);
      strip.textContent = "";
      for (const [key, label] of Object.entries(options)) {
        const button = el("button", null, label);
        button.type = "button";
        button.dataset.value = key;
        button.setAttribute("aria-pressed", String(view[param] === key));
        if (view[param] === key) button.classList.add("on");
        button.addEventListener("click", () => setView({ [param]: key === DEFAULT[param] ? null : key }));
        strip.append(button);
      }
    }

    // New / Modified: same pack, the other half of its story.
    const change = $("a-change");
    change.textContent = "";
    for (const [key, label] of Object.entries(CHANGES)) {
      const button = el("button", null, label);
      button.type = "button";
      button.dataset.value = key;
      const on = changeHas(key);
      const other = key === "new" ? "modified" : "new";
      button.setAttribute("aria-pressed", String(on));
      if (on) button.classList.add("on");
      // The last one on stays on: an empty pack view would show nothing.
      if (on && view.change === key) button.title = "At least one stays on";
      button.addEventListener("click", () => {
        if (on && view.change === key) return;
        const next = on ? other : "both";
        setView({ change: next === DEFAULT.change ? null : next, id: null });
      });
      change.append(button);
    }
  }

  // ── scope loading ────────────────────────────────────────────────────────
  function shardFilesFor(cat) {
    if (!cat) return index.shards.map((shard) => shard.file);
    const files = [];
    for (const entry of index.categories) {
      if (entry.path !== cat && !entry.path.startsWith(`${cat}/`)) continue;
      for (const file of entry.shards) if (!files.includes(file)) files.push(file);
    }
    return files;
  }

  async function loadScope() {
    const token = ++loadToken;
    const files = shardFilesFor(view.cat);
    const version = `?v=${index.version}`;
    const loaded = await Promise.all(files.map((file) => getJson(file + version)));
    if (token !== loadToken) return false;           // a newer category won
    items = [];
    for (const shard of loaded) items.push(...shard.items);
    return true;
  }

  async function ensureSearchRows() {
    if (searchRows) return searchRows;
    const version = `?v=${index.version}`;
    const files = await Promise.all(index.search.files.map((entry) => getJson(entry.file + version)));
    searchRows = [];
    for (const file of files) searchRows.push(...file.items);
    return searchRows;
  }

  // ── modified lists (the Pack filter's "Modified" view, and the badges) ──
  // `patch-<pack>-modified.json` lists the ids whose own raw source that pack
  // CHANGED (pipeline/assets_catalog.py, the same raw→published mapping as
  // `first_pack`, run over the changed rows). They are tiny, and both the
  // Modified filter and the tile badges need them, so every list is fetched once.
  function packEntries() {
    return index.patches || [];
  }

  async function ensureModified() {
    const version = `?v=${index.version}`;
    await Promise.all(packEntries().map(async (entry) => {
      if (!entry.modified_file || modifiedCache.has(entry.modified_file)) return;
      try {
        const data = await getJson(entry.modified_file + version);
        modifiedCache.set(entry.modified_file, new Set(data.ids || []));
      } catch (error) {
        modifiedCache.set(entry.modified_file, new Set());   // an empty view, never a crash
      }
    }));
  }

  // The packs whose CHANGED list carries this id, oldest first.
  function modifiedPacks(id) {
    const out = [];
    for (const entry of packEntries()) {
      const set = entry.modified_file ? modifiedCache.get(entry.modified_file) : null;
      if (set && set.has(id)) out.push(entry.pack);
    }
    return out;
  }

  // The packs the Modified filter accepts: "Any pack" = every pack, "No pack
  // recorded" = none (a file with no pack has no changed list), otherwise the
  // selected pack only.
  function modifiedScope() {
    const pack = scopePack();
    if (pack === "unknown") return new Set();
    if (pack === "all") return new Set(packEntries().map((entry) => entry.pack));
    return new Set([pack]);
  }

  function modifiedIds() {
    const scope = modifiedScope();
    const ids = new Set();
    for (const entry of packEntries()) {
      if (!entry.modified_file || !scope.has(entry.pack)) continue;
      const set = modifiedCache.get(entry.modified_file);
      if (set) for (const id of set) ids.add(id);
    }
    return ids;
  }

  // ── NEW / MODIFIED badges (proven data only) ─────────────────────────────
  // `first_pack` says a pack ADDED the file, a changed list says it rewrote it;
  // nothing else may produce a badge. With a pack selected the badge names THAT
  // pack; with "Any pack" / "No pack recorded" it names the most recent pack
  // that added or changed the file (a same-pack tie keeps NEW).
  function badgeFor(item) {
    const pack = scopePack();
    const modified = modifiedPacks(item.id);
    if (pack !== "all" && pack !== "unknown") {
      if (item.first_pack === pack) return { kind: "new", pack };
      if (modified.includes(pack)) return { kind: "modified", pack };
      return null;
    }
    const candidates = [];
    if (item.first_pack) candidates.push({ kind: "new", pack: item.first_pack });
    for (const changed of modified) candidates.push({ kind: "modified", pack: changed });
    if (!candidates.length) return null;
    return candidates.reduce((best, entry) => (packKey(entry.pack) > packKey(best.pack) ? entry : best));
  }

  // ── owners (suggestions) ─────────────────────────────────────────────────
  // owners.json carries one row per owning unit slug / artifact id: its code,
  // its base code, the English name, every localized name and its file count.
  // The rows are built from the listed items, so a held owner is not in there.
  async function ensureOwners() {
    if (owners) return owners;
    owners = [];
    const entry = ((index.owners || {}).files || [])[0];
    if (!entry) return owners;
    try {
      const data = await getJson(`${entry.file}?v=${index.version}`);
      owners = data.owners || [];
    } catch (error) {
      owners = [];                                    // suggestions are optional
    }
    return owners;
  }

  // Case- and accent-insensitive compare text: "メイリン" keeps its form, "Éclat"
  // becomes "eclat", so a French or Vietnamese name is reachable from a plain
  // ASCII keyboard.
  const norm = (value) => String(value || "")
    .normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();

  function matchScore(owner, query) {
    let score = 0;
    for (const value of [owner.code, owner.base, owner.name, ...Object.values(owner.names || {})]) {
      const text = norm(value);
      if (!text) continue;
      if (text.startsWith(query)) return 2;            // prefix first …
      if (text.includes(query)) score = 1;             // … then substring
    }
    return score;
  }

  function suggestFor(query) {
    const needle = norm(query.trim());
    if (!needle) return [];
    const prefix = [];
    const inner = [];
    for (const owner of owners) {
      const score = matchScore(owner, needle);
      if (score === 2) prefix.push(owner);
      else if (score === 1) inner.push(owner);
    }
    const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
      || a.code.localeCompare(b.code);
    return prefix.sort(byName).concat(inner.sort(byName)).slice(0, SUGGEST_MAX);
  }

  // The owners whose *name* equals the query (any language), plus every owner
  // sharing a matched base. Item names are built from the staged dir's label, so
  // a file named only after the code (`c1191.json`) carries no readable name:
  // this is how "Mei Lin" still finds it.
  function ownersForQuery(query) {
    const needle = norm(query.trim());
    const codes = new Set();
    if (!needle) return codes;
    for (const owner of owners) {
      const same = [owner.code, owner.base, owner.name, ...Object.values(owner.names || {})]
        .some((value) => norm(value) === needle);
      if (same) codes.add(owner.code);
    }
    for (const owner of owners) if (codes.has(owner.base)) codes.add(owner.code);
    return codes;
  }

  function terms(query) {
    return query.toLowerCase().split(/\s+/).filter(Boolean);
  }

  async function applySearch() {
    const query = view.q.trim();
    searchIds = null;
    if (!query) return;
    const list = terms(query);
    if (!list.length) return;
    const rows = await ensureSearchRows();
    await ensureOwners();
    if (view.q.trim() !== query) return;             // the query moved on
    const byOwner = ownersForQuery(query);
    const ids = new Set();
    for (const row of rows) {
      const text = `${row[1]} ${row[2]}`.toLowerCase();
      if (byOwner.size && row[4] && byOwner.has(row[4])) { ids.add(row[0]); continue; }
      if (list.every((term) => text.includes(term))) ids.add(row[0]);
    }
    searchIds = ids;
  }

  // ── filter / sort ────────────────────────────────────────────────────────
  function filtered() {
    const list = terms(view.q);
    const pack = scopePack();
    const out = [];
    for (const item of items) {
      if (list.length) {
        if (searchIds) {
          if (!searchIds.has(item.id)) continue;
        } else {
          const text = `${item.name} ${item.asset_name}`.toLowerCase();
          if (!list.every((term) => text.includes(term))) continue;
        }
      }
      if (view.type !== TYPE_ALL && item.type !== view.type) continue;
      if (view.owner && item.source !== view.owner) continue;
      // New = the pack ADDED it (first_pack); Modified = the pack's CHANGED
      // list (proof only; "No pack recorded" has none). Both on = either.
      const isModified = changeHas("modified") && modifiedSet && modifiedSet.has(item.id);
      const isNew = changeHas("new") && (pack === "all" ? true
        : pack === "unknown" ? !item.first_pack : item.first_pack === pack);
      if (!isNew && !isModified) continue;
      if (view.size !== "all" && sizeBucket(item) !== view.size) continue;
      out.push(item);
    }
    return out;
  }

  const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }) || (a.id < b.id ? -1 : 1);
  const area = (item) => (item.width || 0) * (item.height || 0);

  // Files with an image preview come first in every sort (and inside each pack
  // section); audio, rigs and other preview-less files follow, as in 7dstools.
  const noPreview = (item) => (previewUrl(item) ? 0 : 1);

  function sorted(list) {
    const out = list.slice();
    if (view.sort === "size") out.sort((a, b) => noPreview(a) - noPreview(b) || area(b) - area(a) || byName(a, b));
    else if (view.sort === "patch") {
      out.sort((a, b) => {
        const pa = a.first_pack ? packKey(a.first_pack) : -1;
        const pb = b.first_pack ? packKey(b.first_pack) : -1;
        return pb - pa || noPreview(a) - noPreview(b) || byName(a, b);
      });
    } else out.sort((a, b) => noPreview(a) - noPreview(b) || byName(a, b));
    return out;
  }

  // ── grid geometry ────────────────────────────────────────────────────────
  function measure() {
    const width = $("a-scroller").clientWidth || 900;
    const inner = Math.max(160, width - 36);
    columns = Math.max(1, Math.floor((inner + GAP) / (TILE_TARGET[view.t] + GAP)));
    tileWidth = Math.max(48, (inner - GAP * (columns - 1)) / columns);
    rowHeight = Math.round(tileWidth) + CAPTION[view.t];
  }

  function buildRows(list) {
    const out = [];
    let top = 0;
    const pushItems = (bucket) => {
      for (let i = 0; i < bucket.length; i += columns) {
        out.push({ kind: "items", items: bucket.slice(i, i + columns), top, height: rowHeight });
        top += rowHeight;
      }
    };
    if (view.sort === "patch") {
      const groups = new Map();
      for (const item of list) {
        const key = item.first_pack || "";
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(item);
      }
      const keys = [...groups.keys()].sort((a, b) => {
        if (!a) return 1;
        if (!b) return -1;
        return packKey(b) - packKey(a);
      });
      for (const key of keys) {
        const bucket = groups.get(key);
        out.push({
          kind: "section", top, height: SECTION_H,
          label: key ? `Pack ${key}` : "No pack recorded", count: bucket.length,
        });
        top += SECTION_H;
        pushItems(bucket);
      }
    } else {
      pushItems(list);
    }
    // Absolute position of each row's first item in `ordered` (grouping keeps
    // the same order, so a running cursor is exact) — keyboard navigation and
    // "scroll the deep-linked item into view" need it.
    let cursor = 0;
    for (const row of out) {
      if (row.kind !== "items") continue;
      row.start = cursor;
      cursor += row.items.length;
    }
    return { rows: out, total: top };
  }

  // ── grid rendering ───────────────────────────────────────────────────────
  function schedule() {
    if (renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(() => { renderQueued = false; renderGrid(); });
  }

  function renderGrid() {
    const grid = $("a-grid");
    const scroller = $("a-scroller");
    // Read the scroll position BEFORE clearing: an emptied scroller collapses
    // its content box and the browser clamps scrollTop to 0, so a re-render
    // would otherwise snap the grid back to the top on every scroll.
    const top = scroller.scrollTop;
    const viewport = scroller.clientHeight || 600;
    grid.textContent = "";
    // S tiles have no room for the type tag next to the pack badge (CSS).
    grid.classList.toggle("tiles-s", view.t === "s");
    // An empty result with a restricting filter set: pulse that filter so the
    // cause is visible (most often "New / Modified in pack X"), and offer to
    // drop just it. The pack filter is "restricting" unless it is "Any pack".
    const pack = scopePack();
    const narrowing = [["patch", "a-pack"], ["change", "a-change"],
                       ["type", "a-type"], ["size", "a-size"]]
      .filter(([key]) => (key === "patch" ? pack !== "all" : view[key] && view[key] !== "all" && view[key] !== "both"));
    for (const [, id] of [["patch", "a-pack"], ["change", "a-change"],
                          ["type", "a-type"], ["size", "a-size"]]) {
      const field = $(id) && ($(id).closest(".field") || $(id).closest(".agroup"));
      if (field) field.classList.toggle("nudge", !ordered.length && narrowing.some(([, n]) => n === id));
    }
    if (!ordered.length) {
      const modified = view.change === "modified";
      const empty = el("div", "aempty");
      empty.append(el("h2", null, view.q ? `No asset matches “${view.q}”` : "No asset in this view"),
        el("p", null, pack !== "all"
          ? (modified
            ? "The Modified view keeps only files whose own source that pack rewrote. Switch to New, pick another pack, or let the other filters go."
            : "The pack filter keeps only files new in that pack. Search every pack, or let the other filters go.")
          : "Try another name, or let the type, pack and size filters go."));
      if (pack !== "all") {
        const anyPack = el("button", "ui-btn", "Search every pack");
        anyPack.type = "button";
        anyPack.addEventListener("click", () => setView({ patch: "all", id: null }));
        empty.append(anyPack);
      }
      if (modified) {
        const toNew = el("button", "ui-btn", "Show what the pack added");
        toNew.type = "button";
        toNew.addEventListener("click", () => setView({ change: "new", id: null }));
        empty.append(toNew);
      }
      const clear = el("button", "ui-btn", "Clear filters");
      clear.type = "button";
      clear.addEventListener("click", () => {
        $("a-q").value = "";
        hideSuggest();
        setView({ q: null, owner: null, type: null, patch: null, change: null,
                  size: null, cat: null, id: null });
      });
      empty.append(clear);
      grid.append(empty);
      return;
    }
    const inner = el("div", "agrid-inner");
    inner.style.height = `${gridTotal}px`;
    grid.append(inner);
    if (scroller.scrollTop !== top) scroller.scrollTop = top;

    const first = Math.max(0, Math.floor(top / Math.max(1, rowHeight)) - 3);
    const last = Math.min(rows.length, Math.ceil((top + viewport) / Math.max(1, rowHeight)) + 4);

    for (let i = first; i < last; i += 1) {
      const row = rows[i];
      if (!row) continue;
      if (row.kind === "section") {
        const line = el("div", "asection");
        line.style.top = `${row.top}px`;
        line.style.height = `${row.height}px`;
        line.append(el("span", null, row.label), el("span", "n", fmt(row.count)));
        inner.append(line);
        continue;
      }
      const line = el("div", "arow");
      line.style.top = `${row.top}px`;
      line.style.height = `${row.height}px`;
      row.items.forEach((item, column) => {
        line.append(tile(item, row.start + column));
      });
      inner.append(line);
    }
    if (view.id) {
      const tileNode = inner.querySelector(`.atile[data-id="${view.id}"]`);
      if (tileNode) tileNode.setAttribute("aria-selected", "true");
    }
    grid.setAttribute("aria-activedescendant", focusIndex >= 0 ? `tile-${focusIndex}` : "");
  }

  function tile(item, position) {
    const node = el("button", "atile");
    node.type = "button";
    node.dataset.i = String(position);
    node.dataset.id = item.id;
    node.id = `tile-${position}`;
    node.setAttribute("role", "option");
    node.setAttribute("aria-selected", String(item.id === view.id));
    node.tabIndex = position === (focusIndex >= 0 ? focusIndex : 0) ? 0 : -1;
    node.title = item.name;
    node.style.width = `${tileWidth}px`;

    const box = el("span", `athumb bg-${view.bg}`);
    box.style.aspectRatio = "1 / 1";
    const source = previewUrl(item);
    if (source) {
      const img = document.createElement("img");
      // Reserve the box: the square frame is fixed, and the intrinsic size is
      // declared so the browser never reflows when the bytes arrive.
      img.width = Math.max(1, Math.round(tileWidth));
      img.height = Math.max(1, Math.round(tileWidth));
      img.loading = "lazy";
      img.decoding = "async";
      img.alt = "";
      img.src = source;
      img.addEventListener("error", () => {
        img.remove();
        box.append(el("span", "athumb-empty", "no preview"));
      });
      box.append(img);
    } else {
      box.append(el("span", "athumb-empty", item.type === "audio" ? "audio" : item.type === "video" ? "video" : "no preview"));
    }
    const tag = el("span", "atag", item.type);
    box.append(tag);
    // NEW / MODIFIED chip (7dstools-style): top-right, proven pack data only.
    const badge = badgeFor(item);
    if (badge) {
      const chip = el("span", `abadge abadge-${badge.kind}`,
        badge.kind === "new" ? "NEW" : "MODIFIED");
      chip.title = badge.kind === "new"
        ? `New in pack ${badge.pack}`
        : `Modified in pack ${badge.pack}`;
      box.append(chip);
    }

    const text = el("span", "atext");
    text.append(el("span", "aname", item.name));
    const meta = item.width && item.height ? pixels(item.width, item.height) : bytes(item.size);
    text.append(el("span", "ameta", `${meta}${item.first_pack ? ` · ${item.first_pack}` : ""}`));
    node.append(box, text);

    node.addEventListener("click", () => select(item.id));
    node.addEventListener("focus", () => { focusIndex = position; });
    return node;
  }

  function ensureVisible(indexOfItem) {
    const row = rows.find((entry) => entry.kind === "items" && indexOfItem >= entry.start
      && indexOfItem < entry.start + entry.items.length);
    if (!row) return;
    const scroller = $("a-scroller");
    const top = row.top;
    const bottom = top + row.height;
    if (top < scroller.scrollTop) scroller.scrollTop = top;
    else if (bottom > scroller.scrollTop + scroller.clientHeight) {
      scroller.scrollTop = bottom - scroller.clientHeight;
    }
  }

  function focusTile(indexOfItem) {
    focusIndex = indexOfItem;
    ensureVisible(indexOfItem);
    schedule();
    requestAnimationFrame(() => {
      const node = $("a-grid").querySelector(`.atile[data-i="${indexOfItem}"]`);
      if (node) node.focus({ preventScroll: true });
    });
  }

  // ── detail panel ─────────────────────────────────────────────────────────
  function selectedItem() {
    return ordered.find((item) => item.id === view.id) || null;
  }

  function renderDetail() {
    const panel = $("a-detail");
    const item = selectedItem();
    $("a-body").classList.toggle("has-detail", Boolean(item || view.id));
    if (!item) {
      panel.textContent = "";
      if (!view.id) { panel.hidden = true; return; }
      // A copied link can point outside the current category / filters. Say so
      // instead of showing an empty panel; "Show all" widens the scope.
      panel.hidden = false;
      const head = el("div", "adetail-head");
      const close = el("button", "aicon", "✕");
      close.type = "button";
      close.setAttribute("aria-label", "Close details");
      close.addEventListener("click", () => setView({ id: null }));
      head.append(el("span", "adetail-pos", "not in this view"), close);
      const scroll = el("div", "adetail-scroll");
      scroll.append(el("h2", null, "Not in this view"),
        el("p", "astemr", "That asset is outside the current category and filters."));
      const all = el("button", "ui-btn", "Show all assets");
      all.type = "button";
      all.addEventListener("click", () => {
        $("a-q").value = "";
        hideSuggest();
        // Keep the selection: widening the scope is how a deep link outside the
        // current category is resolved, so the item must survive the jump.
        setView({ cat: null, q: null, owner: null, type: null, patch: null, size: null });
      });
      scroll.append(all);
      panel.append(head, scroll);
      return;
    }
    panel.hidden = false;
    panel.textContent = "";
    const position = ordered.indexOf(item);

    const head = el("div", "adetail-head");
    const prev = el("button", "aicon", "‹");
    prev.type = "button";
    prev.title = "Previous (←)";
    prev.setAttribute("aria-label", "Previous asset");
    prev.disabled = position <= 0;
    prev.addEventListener("click", () => step(-1));
    const next = el("button", "aicon", "›");
    next.type = "button";
    next.title = "Next (→)";
    next.setAttribute("aria-label", "Next asset");
    next.disabled = position < 0 || position >= ordered.length - 1;
    next.addEventListener("click", () => step(1));
    const close = el("button", "aicon", "✕");
    close.type = "button";
    close.title = "Close (Esc)";
    close.setAttribute("aria-label", "Close details");
    close.addEventListener("click", () => setView({ id: null }));
    head.append(prev, el("span", "adetail-pos", `${fmt(position + 1)} / ${fmt(ordered.length)}`), next, close);

    const scroll = el("div", "adetail-scroll");
    const box = el("div", `adetail-preview bg-${view.bg}`);
    const source = previewUrl(item);
    if (item.width && item.height) box.style.aspectRatio = `${item.width} / ${item.height}`;
    else box.style.minHeight = "140px";
    if (source) {
      const img = document.createElement("img");
      img.alt = item.name;
      img.decoding = "async";
      if (item.width) img.width = item.width;
      if (item.height) img.height = item.height;
      img.src = source;
      img.addEventListener("error", () => { img.remove(); box.append(el("span", "athumb-empty", "the preview did not load")); });
      box.append(img);
    } else {
      box.append(el("span", "athumb-empty", item.type === "audio" ? "audio asset — no picture" : "no preview for this file"));
    }
    scroll.append(box);

    const localized = item.names && item.names[E7.getLang()];
    scroll.append(el("h2", null, item.name));
    if (localized && localized !== item.name) scroll.append(el("p", "alocal", localized));
    scroll.append(el("p", "astemr", item.path));

    // A Spine rig is one entry with its files (json + atlas + png): each gets
    // its own download, and the entry-level download / open buttons go away.
    const parts = Array.isArray(item.files) && item.files.length ? item.files : null;
    const url = parts ? null : fileUrl(item);
    const actions = el("div", "aactions");
    if (url) {
      const download = el("a", "ui-btn", "↓ download");
      download.href = url;
      download.setAttribute("download", `${stem(item.path)}${(item.path.match(/\.[^.]+$/) || [""])[0]}`);
      actions.append(download);
    }
    if (url) {
      const open = el("a", "ui-btn", "↗ open");
      open.href = url;
      open.target = "_blank";
      open.rel = "noopener";
      actions.append(open);
    }
    const link = el("button", "ui-btn", "⧉ copy link");
    link.type = "button";
    link.addEventListener("click", async () => {
      const note = panel.querySelector(".acopied");
      try {
        await navigator.clipboard.writeText(location.href);
        note.textContent = "link copied";
      } catch (error) {
        note.textContent = "could not copy — select the address bar";
      }
      note.hidden = false;
    });
    actions.append(link);
    scroll.append(actions);
    if (parts) {
      const box = el("ul", "afiles");
      for (const part of parts) {
        const partUrl = fileUrl(part);
        const name = part.path.split("/").pop();
        const line = el("li");
        line.append(el("span", "afiles-type", part.type),
          el("span", "afiles-name", name),
          el("span", "afiles-size", part.width && part.height
            ? `${pixels(part.width, part.height)} · ${bytes(part.size)}` : bytes(part.size)));
        if (partUrl) {
          const down = el("a", "aicon", "↓");
          down.href = partUrl;
          down.title = `Download ${name}`;
          down.setAttribute("aria-label", `Download ${name}`);
          down.setAttribute("download", name);
          line.append(down);
        }
        box.append(line);
      }
      scroll.append(box);
    }
    const copied = el("p", "acopied");
    copied.hidden = true;
    scroll.append(copied);

    const list = el("dl", "ameta-list");
    const row = (label, value, mono) => {
      if (value == null || value === "") return;
      const wrap = el("div");
      wrap.append(el("dt", null, label));
      const dd = el("dd", mono ? "mono" : null);
      if (value instanceof Node) dd.append(value); else dd.textContent = value;
      wrap.append(dd);
      list.append(wrap);
    };
    row("Name", item.name);
    row("Localized", localized && localized !== item.name ? localized : null);
    row("Asset name", item.asset_name, true);
    const categoryButton = el("button", "alink", item.category);
    categoryButton.type = "button";
    categoryButton.addEventListener("click", () => setView({ cat: item.category, id: null }));
    row("Category", categoryButton);
    row("Type", item.type);
    row("Pixels", item.width && item.height ? pixels(item.width, item.height) : null, true);
    row("File size", bytes(item.size), true);
    row("First pack", item.first_pack ? `pack ${item.first_pack}` : "not recorded");
    // Every pack whose CHANGED list carries this file, newest first (the same
    // proven data as the MODIFIED tile badge).
    const changedIn = modifiedPacks(item.id).slice().reverse();
    row("Modified in", changedIn.length ? changedIn.map((pack) => `pack ${pack}`).join(" · ") : null);
    if (item.source) {
      const href = item.source_kind === "artifact"
        ? "index.html#/artifacts"
        : `index.html#/u/${encodeURIComponent(item.source)}`;
      const anchor = el("a", null, item.source_name || item.source);
      anchor.href = href;
      row(item.source_kind === "artifact" ? "Artifact" : "Unit", anchor);
      row("Slug", item.source, true);
    } else {
      row("Source", "site artwork (no owning unit or artifact)");
    }
    row("Path", item.path, true);
    scroll.append(list);
    panel.append(head, scroll);
  }

  function step(delta) {
    if (!ordered.length) return;
    const at = ordered.indexOf(selectedItem());
    const from = at < 0 ? (delta > 0 ? -1 : 0) : at;
    const next = Math.max(0, Math.min(ordered.length - 1, from + delta));
    select(ordered[next].id);
  }

  function select(id) {
    focusIndex = ordered.findIndex((item) => item.id === id);
    // Moving from one open file to the next replaces the history entry: Back
    // closes the panel instead of walking every file seen (arrow keys, taps).
    setView({ id }, Boolean(view.id));
  }

  // ── render pipeline ──────────────────────────────────────────────────────
  let view = readView();

  function renderStatus() {
    $("a-count").textContent = fmt(ordered.length);
    const scope = view.cat ? `in ${view.cat}` : "in the catalogue";
    $("a-of").textContent = ordered.length === 1 ? `asset ${scope}` : `assets ${scope}`;
    $("a-catalog").textContent = `${fmt(index.counts.entries)} catalogued`;
    renderOwnerChip();
  }

  // The owner the suggestions picked: its own removable chip, because picking
  // one clears the search text (the text would otherwise narrow the owner's
  // files to the ones whose name happens to contain it).
  function renderOwnerChip() {
    const chip = $("a-owner");
    chip.textContent = "";
    if (!view.owner) { chip.hidden = true; return; }
    chip.hidden = false;
    const owner = owners ? owners.find((row) => row.code === view.owner) : null;
    const clear = el("button", null, "✕");
    clear.type = "button";
    clear.title = "Clear this owner";
    clear.setAttribute("aria-label", "Clear the owner filter");
    clear.addEventListener("click", () => setView({ owner: null, id: null }));
    chip.append(el("span", null, `owner · ${owner ? owner.name : view.owner}`),
      el("span", "acode", view.owner), clear);
  }

  // ── search suggestions ───────────────────────────────────────────────────
  // Typing a hero or artifact name offers the code its files are named after
  // (`Mei Lin — c1191 · 140 files`). Picking one filters the grid by owner
  // (`?owner=<code>`), which is exact where the text search is a guess: half the
  // files carry only the code, not the name.
  async function showSuggest(value) {
    const query = (value || "").trim();
    if (query.length < 1) { hideSuggest(); return; }
    await ensureOwners();
    if ($("a-q").value.trim() !== query) return;    // the field moved on
    suggestions = suggestFor(query);
    suggestActive = -1;
    renderSuggest();
  }

  function renderSuggest() {
    const list = $("a-suggest");
    const input = $("a-q");
    list.textContent = "";
    const open = suggestions.length > 0;
    list.hidden = !open;
    input.setAttribute("aria-expanded", String(open));
    if (!open) { input.removeAttribute("aria-activedescendant"); return; }
    suggestions.forEach((owner, i) => {
      const row = el("li", "pick-opt");
      row.id = `a-sug-${i}`;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(i === suggestActive));
      if (i === suggestActive) row.classList.add("active");
      row.append(el("span", "pick-name", owner.name || owner.code),
        el("span", "pick-n", `${owner.code} · ${fmt(owner.files)} files`));
      // Keep the focus in the field: a click must not blur it before it lands.
      row.addEventListener("pointerdown", (event) => event.preventDefault());
      row.addEventListener("click", () => pickOwner(owner));
      row.addEventListener("pointermove", () => setSuggestActive(i));
      list.append(row);
    });
    if (suggestActive >= 0) input.setAttribute("aria-activedescendant", `a-sug-${suggestActive}`);
    else input.removeAttribute("aria-activedescendant");
  }

  function setSuggestActive(index) {
    if (index === suggestActive) return;
    suggestActive = index;
    const list = $("a-suggest");
    [...list.children].forEach((row, i) => {
      row.setAttribute("aria-selected", String(i === index));
      row.classList.toggle("active", i === index);
    });
    const input = $("a-q");
    if (index >= 0) {
      input.setAttribute("aria-activedescendant", `a-sug-${index}`);
      list.children[index]?.scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }

  function hideSuggest() {
    suggestions = [];
    suggestActive = -1;
    renderSuggest();
  }

  function pickOwner(owner) {
    hideSuggest();
    const input = $("a-q");
    input.value = "";
    // Picking an owner is a jump to that owner's files, so the category and the
    // text search let go (they would hide most of them).
    setView({ owner: owner.code, q: null, cat: null, id: null });
  }

  async function refresh(options) {
    const opts = options || {};
    if (opts.load && !(await loadScope())) return;
    if (view.owner) await ensureOwners();            // the chip's label
    renderFilterBadge();
    // The changed lists feed both the Modified filter and the tile badges, so
    // every pack's list is loaded once (they are a few hundred bytes each).
    await ensureModified();
    modifiedSet = changeHas("modified") ? modifiedIds() : null;
    await applySearch();
    ordered = sorted(filtered());
    renderStatus();
    // The detail panel adds/removes a grid column, so the width (and therefore
    // the column count) is measured AFTER it settles.
    renderDetail();
    measure();
    const built = buildRows(ordered);
    rows = built.rows;
    gridTotal = built.total;
    if (opts.resetScroll) $("a-scroller").scrollTop = 0;
    renderGrid();
    // Reveal the selection last: the scroller only has a height once the grid
    // has been painted, so scrolling before that would be clamped to 0.
    if (view.id) {
      const at = ordered.findIndex((item) => item.id === view.id);
      if (at >= 0) { focusIndex = at; ensureVisible(at); renderGrid(); }
    }
    $("a-foot").textContent = `catalog ${index.built_at} · ${index.schema} · ${fmt(index.counts.entries)} files · ${bytes(index.counts.bytes)} · ${fmt(index.patches.length)} packs`;
  }

  function setView(patch, replace) {
    const next = writeView(patch, replace);
    const previous = view;
    view = next;
    if (next.cat !== previous.cat) {
      // Category change: new shards, new grid order, back to the top.
      renderTree();
      refresh({ load: true, resetScroll: true });
      return;
    }
    if (next.t !== previous.t || next.bg !== previous.bg) {
      renderToolbar();
      refresh({ resetScroll: false });
      return;
    }
    if (next.q !== previous.q || next.owner !== previous.owner || next.type !== previous.type
      || next.patch !== previous.patch || next.change !== previous.change
      || next.size !== previous.size || next.sort !== previous.sort) {
      renderToolbar();
      if (next.patch !== previous.patch || next.change !== previous.change) renderTree();
      refresh({ resetScroll: next.sort !== previous.sort });
      return;
    }
    // Selection-only change (open/close/step): no re-filter, but the detail
    // panel toggles a grid column, so re-measure when it did.
    const hadDetail = !$("a-detail").hidden;
    renderDetail();
    if (hadDetail !== !$("a-detail").hidden) {
      measure();
      const built = buildRows(ordered);
      rows = built.rows;
      gridTotal = built.total;
    }
    renderGrid();
  }

  // ── keyboard ─────────────────────────────────────────────────────────────
  function typing(target) {
    return Boolean(target && target.closest("input, select, textarea, [contenteditable='true']"));
  }

  function treeKeydown(event) {
    const tree = $("a-tree");
    const rowsAll = [...tree.querySelectorAll(".atree-row")];
    const current = rowsAll.findIndex((node) => node === document.activeElement);
    if (current < 0) return;
    const row = rowsAll[current];
    const path = row.dataset.path || "";
    const hasChildren = Boolean(row.querySelector(".atree-toggle[aria-expanded]"));
    const open = row.getAttribute("aria-expanded") === "true";
    const focusAt = (index) => {
      const target = rowsAll[Math.max(0, Math.min(rowsAll.length - 1, index))];
      if (target) { rowsAll.forEach((node) => { node.tabIndex = -1; }); target.tabIndex = 0; target.focus(); }
    };
    if (event.key === "ArrowDown") { event.preventDefault(); focusAt(current + 1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); focusAt(current - 1); }
    else if (event.key === "Home") { event.preventDefault(); focusAt(0); }
    else if (event.key === "End") { event.preventDefault(); focusAt(rowsAll.length - 1); }
    else if (event.key === "ArrowRight" && hasChildren && !open) {
      event.preventDefault(); expanded.add(path); renderTree(); focusAt(current);
    } else if (event.key === "ArrowLeft" && hasChildren && open) {
      event.preventDefault(); expanded.delete(path); renderTree(); focusAt(current);
    } else if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectCategory(path); }
  }

  function gridKeydown(event) {
    if (typing(event.target)) return;
    if (!ordered.length) return;
    const current = focusIndex >= 0 ? focusIndex : Math.max(0, ordered.findIndex((item) => item.id === view.id));
    let next = current;
    if (event.key === "ArrowRight") next = current + 1;
    else if (event.key === "ArrowLeft") next = current - 1;
    else if (event.key === "ArrowDown") next = current + columns;
    else if (event.key === "ArrowUp") next = current - columns;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = ordered.length - 1;
    else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (ordered[current]) select(ordered[current].id);
      return;
    } else return;
    event.preventDefault();
    focusTile(Math.max(0, Math.min(ordered.length - 1, next)));
  }

  function onKeydown(event) {
    const target = event.target;
    if (event.key === "/" && !typing(target)) {
      event.preventDefault();
      $("a-q").focus();
      $("a-q").select();
      return;
    }
    if (event.key === "Escape") {
      if (document.body.classList.contains("tree-open")) { closeTree(); return; }
      if (view.id) setView({ id: null });
      return;
    }
    if (typing(target)) return;
    if (target.closest("#a-tree")) { treeKeydown(event); return; }
    const inGrid = target.closest("#a-grid");
    if (inGrid) { gridKeydown(event); return; }
    if (view.id && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
      event.preventDefault();
      step(event.key === "ArrowLeft" ? -1 : 1);
    }
  }

  // ── chrome ───────────────────────────────────────────────────────────────
  let searchTimer = 0;
  function bindChrome() {
    const input = $("a-q");
    input.value = view.q;
    input.addEventListener("input", () => {
      const value = input.value;
      clearTimeout(searchTimer);
      // Typing replaces the history entry, so a search never fills Back.
      searchTimer = setTimeout(() => {
        showSuggest(value);
        view = writeView({ q: value.trim() ? value : null, id: null }, true);
        refresh({});
      }, 170);
    });
    // Combobox keys. Escape only eats itself when the list is open, so the
    // page's own Esc (close the tree drawer, then the detail) still works.
    input.addEventListener("keydown", (event) => {
      const open = suggestions.length > 0;
      if (event.key === "Escape" && open) {
        event.preventDefault();
        event.stopPropagation();
        hideSuggest();
      } else if (open && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : -1;
        const next = suggestActive < 0
          ? (step > 0 ? 0 : suggestions.length - 1)
          : (suggestActive + step + suggestions.length) % suggestions.length;
        setSuggestActive(next);
      } else if (open && event.key === "Enter" && suggestActive >= 0) {
        event.preventDefault();
        pickOwner(suggestions[suggestActive]);
      }
    });
    input.addEventListener("blur", () => hideSuggest());
    document.addEventListener("pointerdown", (event) => {
      if (!suggestions.length) return;
      if (event.target === input || $("a-suggest").contains(event.target)) return;
      hideSuggest();
    });
    document.addEventListener("keydown", onKeydown);
    $("a-scroller").addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", () => { measure(); schedule(); });
    window.addEventListener("popstate", () => {
      view = readView();
      input.value = view.q;
      hideSuggest();
      resolvePackView();          // a param-less entry means "the newest pack"
      renderTree();
      renderToolbar();
      refresh({ load: true });
    });
    $("a-treebtn").addEventListener("click", () => {
      const open = !document.body.classList.contains("tree-open");
      document.body.classList.toggle("tree-open", open);
      $("a-treebtn").setAttribute("aria-expanded", String(open));
      if (open) $("a-tree").querySelector(".atree-row")?.focus();
    });
    $("a-scrim").addEventListener("click", closeTree);
    $("a-filterbtn").addEventListener("click", () => {
      const open = !document.body.classList.contains("filters-open");
      document.body.classList.toggle("filters-open", open);
      $("a-filterbtn").setAttribute("aria-expanded", String(open));
    });
  }

  // The phone toolbar folds type / size / sort / thumbs / backdrop under
  // "Filters"; its badge says how many of those differ from the defaults.
  function renderFilterBadge() {
    const n = ["type", "size", "sort", "t", "bg"].filter((k) => view[k] !== DEFAULT[k]).length;
    const badge = $("a-filtern");
    badge.textContent = String(n);
    badge.hidden = n === 0;
  }

  function closeTree() {
    document.body.classList.remove("tree-open");
    $("a-treebtn").setAttribute("aria-expanded", "false");
  }

  function fatal(error) {
    $("a-grid").textContent = "";
    const card = el("div", "aempty-catalog");
    card.append(el("h2", null, "The asset catalog is not built"),
      el("p", null, "Build it once; the page picks the new files up without a server."),
      el("pre", null, "python pipeline/assets_catalog.py"));
    if (error && error.message) card.append(el("p", null, error.message));
    const retry = el("button", "ui-btn", "Try again");
    retry.type = "button";
    retry.addEventListener("click", () => { jsonCache.clear(); boot(); });
    card.append(retry);
    $("a-grid").append(card);
  }

  async function boot() {
    try {
      index = await getJson(`index.json?v=${Date.now()}`);
    } catch (error) {
      fatal(error);
      return;
    }
    $("a-total").textContent = `${fmt(index.counts.entries)} files.`;
    expanded = new Set(index.tree.map((node) => node.path));
    resolvePackView();
    forwardDeepLink();
    renderTree();
    renderToolbar();
    await refresh({ load: true, resetScroll: true });
  }

  // The pack filter's default is the NEWEST pack, so a param-less load (and the
  // retired `#/updates/packs` redirect's `patch=latest`, and a pack id the
  // catalog no longer lists) resolves to it. Only the page knows what the build
  // wrote, so the URL is rewritten in place to the concrete id — a copied link
  // then names the pack it showed, and Back from `patch=all` returns to it.
  function resolvePackView() {
    const packs = packEntries();
    if (!packs.length) {
      if (view.patch !== "all") view = writeView({ patch: "all" }, true);
      return;
    }
    const newest = packs.reduce((best, entry) =>
      (packKey(entry.pack) > packKey(best.pack) ? entry : best), packs[0]).pack;
    const chosen = view.patch;
    const known = chosen === "all" || chosen === "unknown"
      || packs.some((entry) => entry.pack === chosen);
    if (!known) view = writeView({ patch: newest }, true);
  }

  // A copied link can open a category that is collapsed: expand its ancestors
  // before the first paint.
  function forwardDeepLink() {
    let path = view.cat;
    while (path && path.includes("/")) {
      path = path.slice(0, path.lastIndexOf("/"));
      expanded.add(path);
    }
    if (view.cat) expanded.add(view.cat);
  }

  bindChrome();
  boot();
})();
