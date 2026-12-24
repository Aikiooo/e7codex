// Live viewer export engine: the PNG screenshot and the MP4 / WebM / WebP / APNG
// animation exports of viewer.html (docs/reference/live_viewer.md).
//
// The animation is STEPPED, not filmed: every frame is posed at its exact time
// and drawn at the output size, as fast as the machine allows. The compression is
// what costs, so it is spread: several video encoders side by side (MP4, WebM) or
// one Web Worker per CPU core (WebP, APNG: one still per frame). The containers
// are written here.
//
// This one file is both sides: loaded by viewer.html it defines window.E7Export;
// started as a Worker it answers encode jobs.
"use strict";

// ── bytes ───────────────────────────────────────────────────────────────────
const latin = (s) => Uint8Array.from(s, (c) => c.charCodeAt(0));
const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
const be16 = (n) => [(n >>> 8) & 255, n & 255];
const le24 = (n) => [n & 255, (n >>> 8) & 255, (n >>> 16) & 255];
const le32 = (n) => [n & 255, (n >>> 8) & 255, (n >>> 16) & 255, (n >>> 24) & 255];
function concat(parts) {
  let n = 0;
  for (const p of parts) n += p.length;
  const out = new Uint8Array(n);
  n = 0;
  for (const p of parts) { out.set(p, n); n += p.length; }
  return out;
}

// ── WebP container ──────────────────────────────────────────────────────────
function webpChunk(tag, body) {
  return concat([latin(tag), le32(body.length), body, body.length & 1 ? [0] : []]);
}
// The image chunks (ALPH, VP8, VP8L) of an encoded frame: a plain still, or the
// single ANMF frame libwebp's animation encoder writes.
function webpImageChunks(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const keep = [];
  const walk = (from, to) => {
    for (let at = from; at + 8 <= to;) {
      const tag = String.fromCharCode(...bytes.subarray(at, at + 4));
      const len = view.getUint32(at + 4, true);
      const end = at + 8 + len + (len & 1);
      if (tag === "ANMF") walk(at + 24, at + 8 + len);
      else if (tag === "ALPH" || tag === "VP8 " || tag === "VP8L") keep.push(bytes.subarray(at, end));
      at = end;
    }
  };
  walk(12, bytes.length);
  if (!keep.length) throw new Error("empty WebP frame");
  return concat(keep);
}
function muxWebp(w, h, frames, durations) {
  const size = [...le24(w - 1), ...le24(h - 1)];
  const body = [latin("WEBP"),
    webpChunk("VP8X", [0x12, 0, 0, 0, ...size]),           // animation + alpha
    webpChunk("ANIM", [0, 0, 0, 0, 0, 0])];                // clear, loop for ever
  frames.forEach((f, i) => body.push(webpChunk("ANMF",
    concat([[0, 0, 0, 0, 0, 0, ...size, ...le24(durations[i]), 0x02], f]))));   // replace, don't blend
  const data = concat(body);
  return new Blob([latin("RIFF"), Uint8Array.from(le32(data.length)), data], { type: "image/webp" });
}

// ── PNG / APNG container ────────────────────────────────────────────────────
const CRC = new Uint32Array(256).map((_, n) => {
  for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n;
});
function pngChunk(tag, body) {
  const data = concat([latin(tag), body]);
  let c = 0xffffffff;
  for (let i = 0; i < data.length; i++) c = CRC[(c ^ data[i]) & 255] ^ (c >>> 8);
  return concat([be32(data.length - 4), data, be32((c ^ 0xffffffff) >>> 0)]);
}
const PNG_SIG = [137, 80, 78, 71, 13, 10, 26, 10];
function muxApng(w, h, frames, fps) {
  const parts = [Uint8Array.from(PNG_SIG),
    pngChunk("IHDR", [...be32(w), ...be32(h), 8, 6, 0, 0, 0]),   // RGBA, 8 bits
    pngChunk("acTL", [...be32(frames.length), ...be32(0)])];
  let seq = 0;
  frames.forEach((z, i) => {
    parts.push(pngChunk("fcTL", [...be32(seq++), ...be32(w), ...be32(h), ...be32(0), ...be32(0),
      ...be16(1), ...be16(fps), 0, 0]));
    parts.push(i ? pngChunk("fdAT", concat([be32(seq++), z])) : pngChunk("IDAT", z));
  });
  parts.push(pngChunk("IEND", []));
  return new Blob(parts, { type: "image/png" });
}

// ── MP4 container ───────────────────────────────────────────────────────────
// One video track, index before the data so it starts playing while it loads.
function box(tag, ...parts) {
  const body = concat(parts);
  return concat([be32(body.length + 8), latin(tag), body]);
}
const fullBox = (tag, flags, ...parts) => box(tag, be32(flags), ...parts);
const MATRIX = [0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000].flatMap(be32);
function muxMp4(w, h, fps, samples, avcC) {
  const n = samples.length, scale = fps * 1000, tick = 1000;
  const total = n * tick;
  // Samples come in decode order; `at` is the display index. An encoder that
  // reorders frames needs its offsets shifted so that none is negative.
  const shift = Math.max(0, ...samples.map((s, i) => i - s.at));
  const avc1 = box("avc1", [0, 0, 0, 0, 0, 0, 0, 1], new Uint8Array(16), be16(w), be16(h),
    be32(0x480000), be32(0x480000), be32(0), be16(1), new Uint8Array(32), be16(24), be16(0xffff),
    box("avcC", new Uint8Array(avcC)));
  const keys = samples.flatMap((s, i) => (s.key ? [i + 1] : []));
  const build = (offset) => {
    const stbl = box("stbl",
      fullBox("stsd", 0, be32(1), avc1),
      fullBox("stts", 0, be32(1), be32(n), be32(tick)),
      shift ? fullBox("ctts", 0, be32(n),
        samples.flatMap((s, i) => [...be32(1), ...be32((s.at - i + shift) * tick)])) : [],
      fullBox("stss", 0, be32(keys.length), keys.flatMap(be32)),
      fullBox("stsc", 0, be32(1), be32(1), be32(n), be32(1)),
      fullBox("stsz", 0, be32(0), be32(n), samples.flatMap((s) => be32(s.data.length))),
      fullBox("stco", 0, be32(1), be32(offset)));
    const minf = box("minf", fullBox("vmhd", 1, new Uint8Array(8)),
      box("dinf", fullBox("dref", 0, be32(1), fullBox("url ", 1))), stbl);
    const mdia = box("mdia",
      fullBox("mdhd", 0, be32(0), be32(0), be32(scale), be32(total), be16(0x55c4), be16(0)),
      fullBox("hdlr", 0, be32(0), latin("vide"), new Uint8Array(12), latin("video\0")), minf);
    const edts = shift ? box("edts",
      fullBox("elst", 0, be32(1), be32(total), be32(shift * tick), be32(0x10000))) : [];
    const trak = box("trak",
      fullBox("tkhd", 3, be32(0), be32(0), be32(1), be32(0), be32(total), new Uint8Array(16),
        MATRIX, be32(w * 65536), be32(h * 65536)), edts, mdia);
    return concat([box("ftyp", latin("isom"), be32(512), latin("isomiso2avc1mp41")),
      box("moov", fullBox("mvhd", 0, be32(0), be32(0), be32(scale), be32(total), be32(0x10000),
        be16(0x100), new Uint8Array(10), MATRIX, new Uint8Array(24), be32(2)), trak)]);
  };
  const head = build(build(0).length + 8);
  const size = samples.reduce((s, x) => s + x.data.length, 8);
  return new Blob([head, Uint8Array.from(be32(size)), latin("mdat"), ...samples.map((s) => s.data)],
    { type: "video/mp4" });
}

// ── WebM container ──────────────────────────────────────────────────────────
// VP9 with transparency: each block carries the colour picture and, as its
// "additional" data, a second VP9 picture whose brightness is the alpha.
function ebml(id, ...parts) {
  const body = concat(parts), head = [];
  for (let n = id; n > 0; n = Math.floor(n / 256)) head.unshift(n & 255);
  return concat([head, be32(0x10000000 + body.length), body]);
}
const ebmlUint = (id, n) => ebml(id, be32(n));
function muxWebm(w, h, fps, color, alpha) {
  const n = color.length, ms = (i) => Math.round(i * 1000 / fps);
  const f64 = (v) => new Uint8Array(new Float64Array([v]).buffer).reverse();
  const head = ebml(0x1a45dfa3, ebmlUint(0x4286, 1), ebmlUint(0x42f7, 1), ebmlUint(0x42f2, 4),
    ebmlUint(0x42f3, 8), ebml(0x4282, latin("webm")), ebmlUint(0x4287, 4), ebmlUint(0x4285, 2));
  const info = ebml(0x1549a966, ebmlUint(0x2ad7b1, 1000000), ebml(0x4489, f64(ms(n))),
    ebml(0x4d80, latin("e7codex")), ebml(0x5741, latin("e7codex")));
  const tracks = ebml(0x1654ae6b, ebml(0xae, ebmlUint(0xd7, 1), ebmlUint(0x73c5, 1), ebmlUint(0x83, 1),
    ebmlUint(0x9c, 0), ebml(0x86, latin("V_VP9")), ebmlUint(0x23e383, Math.round(1e9 / fps)),
    ebmlUint(0x55ee, 1), ebml(0xe0, ebmlUint(0xb0, w), ebmlUint(0xba, h), ebmlUint(0x53c0, 1),
      ebml(0x55b0, ebmlUint(0x55b1, 1), ebmlUint(0x55b9, 1), ebmlUint(0x55ba, 1), ebmlUint(0x55bb, 1)))));
  const clusters = [];                   // one per key frame
  for (let i = 0; i < n;) {
    const first = i, parts = [ebmlUint(0xe7, ms(first))];
    do {
      const block = [0x81, ...be16(ms(i) - ms(first)), 0];
      parts.push(ebml(0xa0, ebml(0xa1, block, color[i].data),
        ebml(0x75a1, ebml(0xa6, ebmlUint(0xee, 1), ebml(0xa5, alpha[i].data))),
        ebmlUint(0x9b, ms(i + 1) - ms(i)),
        color[i].key ? [] : ebml(0xfb, be16(ms(i - 1) - ms(i)))));
      i++;
    } while (i < n && !color[i].key);
    clusters.push({ at: ms(first), bytes: ebml(0x1f43b675, ...parts) });
  }
  const cues = (base) => {
    let at = base;
    return ebml(0x1c53bb6b, ...clusters.map((c) => {
      const cue = ebml(0xbb, ebmlUint(0xb3, c.at), ebml(0xb7, ebmlUint(0xf7, 1), ebmlUint(0xf1, at)));
      at += c.bytes.length;
      return cue;
    }));
  };
  const index = cues(info.length + tracks.length + cues(0).length);
  return new Blob([head, ebml(0x18538067, info, tracks, index, ...clusters.map((c) => c.bytes))],
    { type: "video/webm" });
}

if (typeof WorkerGlobalScope !== "undefined" && self instanceof WorkerGlobalScope) workerSide();
else window.E7Export = pageSide();

// ═════════════════════════════════════════════════════════════════════════════
// Worker: one picture in, its compressed bytes out.
// ═════════════════════════════════════════════════════════════════════════════
function workerSide() {
  let canvas = null, ctx = null, wasm = null;

  const pixels = (bitmap) => {
    const { width, height } = bitmap;
    if (!canvas || canvas.width !== width || canvas.height !== height) {
      canvas = new OffscreenCanvas(width, height);
      ctx = canvas.getContext("2d", { willReadFrequently: true });
    }
    ctx.globalCompositeOperation = "copy";
    ctx.drawImage(bitmap, 0, 0);
    bitmap.close();
  };

  async function webp(quality) {
    const blob = await canvas.convertToBlob({ type: "image/webp", quality: quality / 100 });
    if (blob.type === "image/webp") return webpImageChunks(new Uint8Array(await blob.arrayBuffer()));
    // Safari can't write WebP: libwebp (WASM) does it, one frame at a time.
    if (!wasm) wasm = import("./webp-wasm.js").then((m) => m.default());
    const lib = await wasm;
    const { width, height } = canvas;
    const vec = new lib.VectorWebPAnimationFrame();
    vec.push_back({ duration: 100, data: new Uint8Array(ctx.getImageData(0, 0, width, height).data.buffer),
                    config: { lossless: 0, quality }, has_config: true });
    const out = lib.encodeAnimation(width, height, true, vec);
    vec.delete();
    if (!out) throw new Error("WebP encoder failed");
    return webpImageChunks(new Uint8Array(out));
  }

  // The zlib stream of a PNG's rows, each stored as its difference with the row
  // above ("Up"), four bytes at a time: within 1% of the size of the usual
  // five-filter search for a fraction of its time.
  async function pngRows() {
    const { width, height } = canvas;
    const px = new Uint32Array(ctx.getImageData(0, 0, width, height).data.buffer);
    const out = new Uint8Array((width * 4 + 1) * height);
    const row = new Uint32Array(width), bytes = new Uint8Array(row.buffer);
    for (let y = 0, i = 0, at = 0; y < height; y++, at += width * 4 + 1) {
      for (let x = 0; x < width; x++, i++) {
        const a = px[i], b = y ? px[i - width] : 0;
        row[x] = ((a | 0x80808080) - (b & 0x7f7f7f7f)) ^ ((a ^ ~b) & 0x80808080);
      }
      out[at] = 2;
      out.set(bytes, at + 1);
    }
    const z = new Blob([out]).stream().pipeThrough(new CompressionStream("deflate"));
    return new Uint8Array(await new Response(z).arrayBuffer());
  }

  self.onmessage = async ({ data: { id, bitmap, format, quality } }) => {
    try {
      pixels(bitmap);
      const bytes = format === "webp" ? await webp(quality)
        : format === "apng" ? await pngRows()
        : new Uint8Array(await (await canvas.convertToBlob({ type: "image/png" })).arrayBuffer());
      self.postMessage({ id, bytes }, [bytes.buffer]);
    } catch (e) {
      self.postMessage({ id, error: e.message || String(e) });
    }
  };
}

// ═════════════════════════════════════════════════════════════════════════════
// Page
// ═════════════════════════════════════════════════════════════════════════════
function pageSide() {
  const MAX_SIDE = 4096;                 // largest canvas every GPU and H.264 level takes
  const even = (n) => Math.max(2, Math.round(n / 2) * 2);
  const makeCanvas = (w, h) => {
    const c = document.createElement("canvas");
    c.width = w; c.height = h;
    return c;
  };
  class Cancelled extends Error {}
  class NoVideo extends Error {}         // this browser can't encode video

  // Draws a player `up` times larger than its canvas, then shrinks it on the GPU.
  // Copying a WebGL canvas elsewhere goes through main memory in Firefox, so what
  // leaves the player must be no larger than the output. null without WebGL 2.
  function shrinker(gl, w, h, up) {
    if (!gl.blitFramebuffer) return null;
    const shader = (type, src) => {
      const o = gl.createShader(type);
      gl.shaderSource(o, "#version 300 es\nprecision highp float;" + src);
      gl.compileShader(o);
      return o;
    };
    const program = gl.createProgram();
    const parts = [
      shader(gl.VERTEX_SHADER, "out vec2 uv;void main(){uv=vec2(gl_VertexID&1,gl_VertexID>>1)*2.;gl_Position=vec4(uv*2.-1.,0,1);}"),
      shader(gl.FRAGMENT_SHADER, "uniform sampler2D t;in vec2 uv;out vec4 o;void main(){o=texture(t,uv);}")];
    for (const o of parts) gl.attachShader(program, o);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error("export shader: " + gl.getProgramInfoLog(program));
    const W = w * up, H = h * up;
    const drawn = gl.createFramebuffer(), store = gl.createRenderbuffer();
    gl.bindRenderbuffer(gl.RENDERBUFFER, store);
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, gl.getParameter(gl.SAMPLES), gl.RGBA8, W, H);
    gl.bindFramebuffer(gl.FRAMEBUFFER, drawn);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, store);
    const resolved = gl.createFramebuffer(), texture = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, W, H);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.bindFramebuffer(gl.FRAMEBUFFER, resolved);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    return {
      w, h, up,
      begin() { gl.bindFramebuffer(gl.FRAMEBUFFER, drawn); },
      end() {
        gl.bindFramebuffer(gl.READ_FRAMEBUFFER, drawn);
        gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, resolved);
        gl.blitFramebuffer(0, 0, W, H, 0, 0, W, H, gl.COLOR_BUFFER_BIT, gl.NEAREST);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, w, h);
        gl.disable(gl.BLEND);
        gl.useProgram(program);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      },
      free() {
        gl.deleteFramebuffer(drawn); gl.deleteFramebuffer(resolved);
        gl.deleteRenderbuffer(store); gl.deleteTexture(texture); gl.deleteProgram(program);
        for (const o of parts) gl.deleteShader(o);
      },
    };
  }

  // Borrow the viewer's own players (their textures are already on the GPU) to
  // draw at any size and time. While borrowed, spine-player's render loop keeps
  // ticking but draws nothing. give() puts every value back and repaints, so a
  // borrow that ends in the same task is never seen on screen.
  function borrow(players) {
    const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
    const saved = players.map((p) => ({
      p, draw: own(p, "drawFrame") ? p.drawFrame : null, paused: p.paused,
      viewport: p.currentViewport, previous: p.previousViewport,
      width: p.canvas.width, height: p.canvas.height,
      times: p.animationState.tracks.map((t) => t && t.trackTime),
      paint: p.drawFrame.bind(p),
    }));
    for (const { p } of saved) {
      p.paused = true;                   // the field, not pause(): no control bar, no clock
      p.previousViewport = null;
      p.drawFrame = (next) => { if (next !== false) requestAnimationFrame(() => p.drawFrame()); };
    }
    const seek = (p, t) => {
      for (const track of p.animationState.tracks) if (track) track.trackTime = t;
      p.animationState.apply(p.skeleton);
    };
    return {
      // Draw player i; view = the world rectangle that fills the canvas. t is
      // absent for "as posed now". up: drawn that much larger, then shrunk (the
      // canvas itself comes out larger where the GPU can't shrink it).
      paint(i, view, w, h, t, up = 1) {
        const s = saved[i], { p, paint } = s;
        if (s.shrink && (s.shrink.w !== w || s.shrink.h !== h || s.shrink.up !== up)) {
          s.shrink.free();
          s.shrink = null;
        }
        if (up > 1 && !s.shrink) s.shrink = shrinker(p.context.gl, w, h, up);
        const shrink = up > 1 ? s.shrink : null;
        if (!shrink) { w *= up; h *= up; up = 1; }
        p.sceneRenderer.resize = function () {
          if (p.canvas.width !== w || p.canvas.height !== h) { p.canvas.width = w; p.canvas.height = h; }
          this.context.gl.viewport(0, 0, w * up, h * up);
          this.camera.setViewport(w, h);
        };
        p.currentViewport = { ...view, padLeft: 0, padRight: 0, padTop: 0, padBottom: 0 };
        if (t !== undefined) seek(p, t);
        if (shrink) shrink.begin();
        paint(false);
        if (shrink) shrink.end();
        return p.canvas;
      },
      give() {
        for (const s of saved) {
          const { p } = s;
          if (s.shrink) s.shrink.free();
          delete p.sceneRenderer.resize;
          if (s.draw) p.drawFrame = s.draw; else delete p.drawFrame;
          p.currentViewport = s.viewport;
          p.previousViewport = s.previous;
          p.animationState.tracks.forEach((track, i) => { if (track) track.trackTime = s.times[i]; });
          p.animationState.apply(p.skeleton);
          p.canvas.width = s.width; p.canvas.height = s.height;
          s.paint(false);
          p.paused = s.paused;
        }
      },
    };
  }

  // Atlas pixels per world unit where the art is finest: drawing below that loses
  // detail, drawing above it only enlarges.
  function artDensity(p) {
    let best = 0;
    for (const slot of p.skeleton.drawOrder) {
      const a = slot.getAttachment();
      if (!a || !a.region || !slot.color.a) continue;
      const b = slot.bone, r = a.region;
      const bone = Math.sqrt(Math.abs(b.a * b.d - b.b * b.c));
      let texels = 0, world = 0;
      if (a.triangles && a.regionUVs) {
        const v = new Float32Array(a.worldVerticesLength), u = a.regionUVs;
        a.computeWorldVertices(slot, 0, a.worldVerticesLength, v, 0, 2);
        const area = (m, i, j, k) => Math.abs((m[2 * j] - m[2 * i]) * (m[2 * k + 1] - m[2 * i + 1])
          - (m[2 * k] - m[2 * i]) * (m[2 * j + 1] - m[2 * i + 1]));
        for (let i = 0; i < a.triangles.length; i += 3) {
          const [x, y, z] = [a.triangles[i], a.triangles[i + 1], a.triangles[i + 2]];
          world += area(v, x, y, z);
          texels += area(u, x, y, z) * r.originalWidth * r.originalHeight;
        }
      } else if (a.width && a.height) {
        world = Math.abs(a.width * a.height * a.scaleX * a.scaleY) * bone * bone;
        texels = r.originalWidth * r.originalHeight;
      }
      if (world > 400) best = Math.max(best, Math.sqrt(texels / world));
    }
    return Math.min(best, 4);
  }

  // scene = {
  //   players: [SpinePlayer]            back to front, all in the same world space
  //   view:    { x, y, width, height }  the world rectangle on screen
  //   plate:   Image | null             picture behind them; it frames the output
  //   fill:    colour behind an opaque output
  //   over:    (ctx, view, front) =>    draws extra canvases (still only)
  // }
  function drawScene(lease, scene, ctx, view, w, h, t, over, up) {
    const { width: W, height: H } = ctx.canvas;
    if (over) over(ctx, view, false);
    scene.players.forEach((_, i) => {
      ctx.drawImage(lease.paint(i, view, w, h, t, up), 0, 0, W, H);
    });
    if (over) over(ctx, view, true);
  }

  // The part of the view that is ever painted. Every sampled pose is stacked on
  // one small canvas, so only one read-back is needed.
  function inkView(lease, scene, times, over) {
    const v = scene.view, k = 512 / Math.max(v.width, v.height);
    const w = Math.max(8, Math.round(v.width * k)), h = Math.max(8, Math.round(v.height * k));
    const ctx = makeCanvas(w, h).getContext("2d");
    for (const t of times) drawScene(lease, scene, ctx, v, w, h, t, over);
    const px = ctx.getImageData(0, 0, w, h).data;
    let x0 = w, y0 = h, x1 = -1, y1 = -1;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      if (!px[(y * w + x) * 4 + 3]) continue;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      if (y > y1) y1 = y;
    }
    if (x1 < 0) throw new Error("nothing visible to export");
    x0 = Math.max(0, x0 - 2); y0 = Math.max(0, y0 - 2);
    x1 = Math.min(w, x1 + 3); y1 = Math.min(h, y1 + 3);
    const sx = v.width / w, sy = v.height / h;
    return { x: v.x + x0 * sx, y: v.y + (h - y1) * sy, width: (x1 - x0) * sx, height: (y1 - y0) * sy };
  }

  function outputSize({ plate }, view, height) {
    const ratio = plate ? plate.naturalWidth / plate.naturalHeight : view.width / view.height;
    const h = Math.min(height, MAX_SIDE, MAX_SIDE / ratio);
    return [Math.max(4, Math.round(h * ratio / 4) * 4), even(h)];
  }

  function drawPlate(ctx, plate) {
    const { width: W, height: H } = ctx.canvas;
    const s = Math.max(W / plate.naturalWidth, H / plate.naturalHeight);
    const w = plate.naturalWidth * s, h = plate.naturalHeight * s;
    ctx.drawImage(plate, (W - w) / 2, (H - h) / 2, w, h);
  }

  // ── encoders ──────────────────────────────────────────────────────────────
  let pool = null;
  function workers() {
    if (pool) return pool;
    const cores = navigator.hardwareConcurrency || 4;
    const list = Array.from({ length: Math.max(1, Math.min(12, cores - 2)) },
      () => new Worker("viewer-export.js"));
    const waiting = new Map();
    let next = 0;
    for (const w of list) {
      w.onmessage = ({ data }) => {
        const job = waiting.get(data.id);
        waiting.delete(data.id);
        if (data.error) job.reject(new Error(data.error)); else job.resolve(data.bytes);
      };
      w.onerror = (e) => {
        for (const job of waiting.values()) job.reject(new Error(e.message || "export worker failed"));
        waiting.clear();
      };
    }
    pool = {
      size: list.length,
      run: (bitmap, format, quality) => new Promise((resolve, reject) => {
        const id = next++;
        waiting.set(id, { resolve, reject });
        list[id % list.length].postMessage({ id, bitmap, format, quality }, [bitmap]);
      }),
    };
    return pool;
  }

  // Stills through the workers. add() waits while every worker already has a
  // picture queued behind the one it is compressing, which bounds the memory.
  function stillSink(format, w, h, fps, count) {
    const pool = workers(), out = new Array(count), live = new Set();
    let failed = null, done = 0;
    return {
      steps: Array.from({ length: count }, (_, frame) => ({ frame })),
      get done() { return done; },
      async add(canvas, { frame: i }) {
        const job = pool.run(await createImageBitmap(canvas), format, 90)
          .then((b) => { out[i] = b; done++; }, (e) => { failed = failed || e; })
          .finally(() => live.delete(job));
        live.add(job);
        while (live.size >= pool.size * 2) await Promise.race(live);
        if (failed) throw failed;
      },
      async end(tick) {
        while (live.size) { await Promise.race(live); tick(); }
        if (failed) throw failed;
        if (format === "apng") return muxApng(w, h, out, fps);
        const ms = (i) => Math.round(i * 1000 / fps);
        return muxWebp(w, h, out, out.map((_, i) => ms(i + 1) - ms(i)));
      },
      close() {},
    };
  }

  // One video encoder on frames `first`… of the loop. The first `warm` pictures
  // it is given come before its stretch and are dropped from the result.
  function lane(config, fps, first, warm) {
    const samples = [];
    let failed = null, setup = null;
    const enc = new VideoEncoder({
      output(chunk, meta) {
        if (meta && meta.decoderConfig && meta.decoderConfig.description) {
          setup = new Uint8Array(meta.decoderConfig.description);
        }
        const k = Math.round(chunk.timestamp * fps / 1e6) - warm;
        if (k < 0) return;
        const data = new Uint8Array(chunk.byteLength);
        chunk.copyTo(data);
        samples.push({ data, key: chunk.type === "key", at: first + k });
      },
      error(e) { failed = failed || e; },
    });
    enc.configure(config);
    const check = () => { if (failed) throw failed; };
    return {
      samples,
      get setup() { return setup; },
      time: (k) => ({ timestamp: Math.round((k + warm) * 1e6 / fps), duration: Math.round(1e6 / fps) }),
      async push(frame, k) {
        check();
        enc.encode(frame, { keyFrame: k === -warm || k % (fps * 2) === 0 });
        frame.close();
        while (!failed && enc.encodeQueueSize > 4) {
          await new Promise((r) => { enc.addEventListener("dequeue", r, { once: true }); setTimeout(r, 50); });
        }
      },
      async flush() { await enc.flush(); check(); },
      close() { if (enc.state !== "closed") enc.close(); },
    };
  }
  // The loop cut in equal stretches encoded side by side, in turn so that every
  // encoder stays busy.
  function stretches(count, parts, warm) {
    const span = Math.ceil(count / parts), steps = [];
    for (let k = -warm; k < span; k++) {
      for (let p = 0; p < parts; p++) {
        const i = p * span + k;
        if (i < count) steps.push({ frame: (i + count * warm) % count, p, k });
      }
    }
    return { span, steps };
  }
  // Wait for the encoders to finish what is queued, still listening for a cancel.
  async function drain(lanes, tick) {
    let over = false;
    const all = Promise.all(lanes.map((l) => l.flush())).finally(() => { over = true; });
    all.catch(() => {});                 // reported by the await below
    while (!over) {
      await Promise.race([all, new Promise((r) => setTimeout(r, 100))]);
      if (!over) tick();
    }
    await all;
  }
  async function firstSupported(configs) {
    if (typeof VideoEncoder === "undefined") throw new NoVideo();
    for (const c of configs) {
      const ok = await VideoEncoder.isConfigSupported(c).catch(() => null);
      if (ok && ok.supported) return c;
    }
    throw new NoVideo();
  }

  // H.264 through the browser's software encoder: several beat the single queue
  // of a GPU encoder (and Chrome's GPU path on Windows writes full-range pixels in
  // a stream marked limited: dark tones crushed). The first pictures of an encoder
  // are coarse until its rate control settles, hence the warm-up.
  async function mp4Sink(w, h, fps, count) {
    const bitrate = Math.round(Math.max(6e6, Math.min(80e6, w * h * fps * 0.25)));
    const config = await firstSupported(["prefer-software", "no-preference"].flatMap((hardwareAcceleration) =>
      ["avc1.640034", "avc1.640033", "avc1.640028", "avc1.4d0034", "avc1.42e034"].map((codec) => ({
        codec, width: w, height: h, bitrate, framerate: fps, hardwareAcceleration, avc: { format: "avc" } }))));
    const parts = config.hardwareAcceleration === "prefer-software"
      ? Math.max(1, Math.min(4, Math.floor(count / 60))) : 1;
    const warm = 6, { span, steps } = stretches(count, parts, warm);
    const lanes = Array.from({ length: parts }, (_, p) => lane(config, fps, p * span, warm));
    return {
      steps,
      get done() { return lanes.reduce((n, l) => n + l.samples.length, 0); },
      add: (canvas, { p, k }) => lanes[p].push(new VideoFrame(canvas, lanes[p].time(k)), k),
      async end(tick) {
        await drain(lanes, tick);
        if (lanes.some((l) => String(l.setup) !== String(lanes[0].setup))) {
          throw new Error("video segments don't match");
        }
        return muxMp4(w, h, fps, lanes.flatMap((l) => l.samples), lanes[0].setup);
      },
      close() { for (const l of lanes) l.close(); },
    };
  }

  // Splits a transparent picture into the two a WebM stores. Colour: opaque. The
  // few see-through pixels along the outline take the colour of the nearest painted
  // ones (from the mipmaps), because the video codec blurs across the outline and
  // would drag a dark fringe in. The rest is black: it is what players that ignore
  // the alpha (VLC, Discord) show behind the character. Alpha: raw bytes, four to a
  // pixel so one small read-back does.
  function alphaSplitter(w, h) {
    const canvas = makeCanvas(w, h);
    const gl = canvas.getContext("webgl2", { alpha: false, antialias: false, depth: false });
    if (!gl) throw new NoVideo();
    const program = (main) => {
      const p = gl.createProgram();
      const add = (type, src) => {
        const o = gl.createShader(type);
        gl.shaderSource(o, "#version 300 es\nprecision highp float;" + src);
        gl.compileShader(o);
        gl.attachShader(p, o);
      };
      add(gl.VERTEX_SHADER, "void main(){vec2 v=vec2(gl_VertexID&1,gl_VertexID>>1);gl_Position=vec4(v*4.-1.,0,1);}");
      add(gl.FRAGMENT_SHADER, `uniform sampler2D t;uniform vec2 size;out vec4 o;void main(){${main}}`);
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error("export shader: " + gl.getProgramInfoLog(p));
      gl.useProgram(p);
      gl.uniform2f(gl.getUniformLocation(p, "size"), w, h);
      return p;
    };
    const color = program(`
      vec2 uv = vec2(gl_FragCoord.x, size.y - gl_FragCoord.y) / size;
      vec4 c = textureLod(t, uv, 0.);
      for (float l = 1.; l < 4. && c.a < .02; l++) c = textureLod(t, uv, l);
      o = vec4(c.a < .02 ? vec3(0) : c.rgb / c.a, 1);`);
    const alpha = program(`
      ivec2 p = ivec2(gl_FragCoord.xy) * ivec2(4, 1);
      o = vec4(texelFetch(t, p, 0).a, texelFetch(t, p + ivec2(1, 0), 0).a,
               texelFetch(t, p + ivec2(2, 0), 0).a, texelFetch(t, p + ivec2(3, 0), 0).a);`);
    const texture = (filter) => {
      const t = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      return t;
    };
    const packed = texture(gl.NEAREST);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, w / 4, h);
    const target = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, target);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, packed, 0);
    texture(gl.LINEAR_MIPMAP_NEAREST);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
    const yuv = new Uint8Array(w * h * 3 / 2).fill(128);
    return {
      canvas,                            // holds the colour picture after split()
      split(source) {
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
        gl.generateMipmap(gl.TEXTURE_2D);
        gl.bindFramebuffer(gl.FRAMEBUFFER, target);
        gl.viewport(0, 0, w / 4, h);
        gl.useProgram(alpha);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        gl.readPixels(0, 0, w / 4, h, gl.RGBA, gl.UNSIGNED_BYTE, yuv, 0);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, w, h);
        gl.useProgram(color);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        return yuv;
      },
      close() { gl.getExtension("WEBGL_lose_context").loseContext(); },
    };
  }

  // Transparent VP9. No browser encodes alpha itself, so two encoders per stretch
  // do it: colour and alpha. A target bitrate beats a fixed quantizer here (same
  // quality for a third less), at the price of the warm-up. "realtime" is how Chrome
  // encodes VP9 whatever it is told; Firefox's default mode is several times slower.
  async function webmSink(w, h, fps, count) {
    const rate = (bits) => Math.round(Math.max(1.5e6, Math.min(80e6, w * h * fps * bits)));
    const config = await firstSupported(["prefer-software", "no-preference"].map((hardwareAcceleration) => (
      { codec: "vp09.00.51.08", width: w, height: h, framerate: fps, bitrate: rate(0.3), hardwareAcceleration,
        latencyMode: "realtime" })));
    const parts = Math.max(1, Math.min(4, Math.floor(count / 60)));
    const warm = 6, { span, steps } = stretches(count, parts, warm);
    const splitter = alphaSplitter(w, h);
    const make = (bits) => Array.from({ length: parts }, (_, p) =>
      lane({ ...config, bitrate: rate(bits) }, fps, p * span, warm));
    const color = make(0.3), alpha = make(0.2), all = [...color, ...alpha];
    return {
      steps,
      get done() { return all.reduce((n, l) => n + l.samples.length, 0) / 2; },
      async add(canvas, { p, k }) {
        const yuv = splitter.split(canvas), time = color[p].time(k);
        const picture = new VideoFrame(splitter.canvas, time);
        const mask = new VideoFrame(yuv, { ...time, format: "I420", codedWidth: w, codedHeight: h });
        await Promise.all([color[p].push(picture, k), alpha[p].push(mask, k)]);
      },
      async end(tick) {
        await drain(all, tick);
        return muxWebm(w, h, fps, color.flatMap((l) => l.samples), alpha.flatMap((l) => l.samples));
      },
      close() { for (const l of all) l.close(); splitter.close(); },
    };
  }

  // ── the two exports ───────────────────────────────────────────────────────
  // The picture on screen now, cropped to what is painted, at least as fine as
  // the art itself.
  function still(scene) {
    const lease = borrow(scene.players);
    let out;
    try {
      const view = scene.plate ? scene.view : inkView(lease, scene, [undefined], scene.over);
      const density = Math.max(0, ...scene.players.map(artDensity));
      const [w, h] = outputSize(scene, view, Math.max(2160, view.height * density));
      const ctx = makeCanvas(w, h).getContext("2d");
      ctx.imageSmoothingQuality = "high";
      if (scene.plate) drawPlate(ctx, scene.plate);
      drawScene(lease, scene, ctx, view, w, h, undefined, scene.over);
      out = ctx.canvas;
    } finally { lease.give(); }
    return createImageBitmap(out).then((b) => workers().run(b, "png"))
      .then((png) => ({ blob: new Blob([png], { type: "image/png" }), width: out.width, height: out.height }));
  }

  // One whole loop, `duration` seconds long. format: "mp4" | "webm" | "webp" | "apng".
  // onProgress(0..1) returns false to cancel.
  async function animation(scene, { format, height, duration, onProgress }) {
    const fps = format === "mp4" || format === "webm" ? 60 : 30;
    const count = Math.max(1, Math.round(duration * fps));
    const lease = borrow(scene.players);
    let sink = null;
    try {
      const looks = Math.min(240, count);
      const view = scene.plate ? scene.view
        : inkView(lease, scene, Array.from({ length: looks }, (_, i) => duration * i / looks));
      const [w, h] = outputSize(scene, view, height);   // w is a multiple of 4
      // An output coarser than the art is drawn twice as large, then halved: a
      // GPU reads four art pixels at most, so shrinking in one go would shimmer.
      const density = Math.max(0, ...scene.players.map(artDensity));
      const up = h / view.height < density && Math.max(w, h) * 2 <= MAX_SIDE ? 2 : 1;
      const opaque = format === "mp4";
      sink = format === "mp4" ? await mp4Sink(w, h, fps, count)
        : format === "webm" ? await webmSink(w, h, fps, count) : stillSink(format, w, h, fps, count);
      const ctx = makeCanvas(w, h).getContext("2d", { alpha: !opaque });
      const tick = () => { if (onProgress(sink.done / count) === false) throw new Cancelled(); };
      for (const step of sink.steps) {
        if (opaque) { ctx.fillStyle = scene.fill; ctx.fillRect(0, 0, w, h); } else ctx.clearRect(0, 0, w, h);
        if (scene.plate) drawPlate(ctx, scene.plate);
        drawScene(lease, scene, ctx, view, w, h, duration * step.frame / count, null, up);
        await sink.add(ctx.canvas, step);
        tick();
      }
      const blob = await sink.end(tick);
      return { blob, width: w, height: h };
    } finally {
      if (sink) sink.close();
      lease.give();
    }
  }

  return { still, animation, Cancelled, NoVideo };
}
