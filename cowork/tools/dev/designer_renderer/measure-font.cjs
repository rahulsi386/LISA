// Build-time only: export advances and vertical bounds, never glyph shapes or font bytes.
const fs = require("node:fs");
const path = require("node:path");

function shapingCore() {
  const abort = () => { throw new Error("HarfBuzz aborted"); };
  const module = new WebAssembly.Module(fs.readFileSync(path.join(__dirname, "vendor", "harfbuzz.wasm")));
  const hb = new WebAssembly.Instance(module, {
    env: {
      _abort_js: abort, _setitimer_js: abort, _emscripten_runtime_keepalive_clear() {},
      emscripten_resize_heap(bytes) {
        const pages = Math.ceil((bytes - hb.memory.buffer.byteLength) / 65536);
        try { if (pages > 0) hb.memory.grow(pages); return 1; } catch { return 0; }
      },
    },
    wasi_snapshot_preview1: { proc_exit: abort },
  }).exports;
  hb.__wasm_call_ctors();
  return hb;
}

const hb = shapingCore();
const bytes = fs.readFileSync(process.argv[2]);
const data = hb.malloc(bytes.length);
new Uint8Array(hb.memory.buffer, data, bytes.length).set(bytes);
const blob = hb.hb_blob_create(data, bytes.length, 0, 0, 0);
const face = hb.hb_face_create(blob, 0);
const font = hb.hb_font_create(face);
const set = hb.hb_set_create();
hb.hb_face_collect_unicodes(face, set);
const count = hb.hb_set_get_population(set);
const codes = hb.malloc(4 * count);
if (hb.hb_set_next_many(set, 0xffffffff, codes, count) !== count) throw Error("Incomplete Unicode coverage");
const points = Array.from(new Uint32Array(hb.memory.buffer, codes, count));
const extents = hb.malloc(16), glyphId = hb.malloc(4), variation = hb.malloc(8);
const table = { units: hb.hb_face_get_upem(face), weights: {} };
for (const weight of [400, 500, 550, 600, 650, 700]) {
  const axis = new DataView(hb.memory.buffer, variation, 8);
  axis.setUint32(0, 0x77676874, true);
  axis.setFloat32(4, weight, true);
  hb.hb_font_set_variations(font, variation, 1);
  const rows = table.weights[weight] = {};
  for (const point of points) {
    if (!hb.hb_font_get_nominal_glyph(font, point, glyphId)) throw Error(`Missing glyph for ${point}`);
    const glyph = new Uint32Array(hb.memory.buffer, glyphId, 1)[0];
    const box = new Int32Array(hb.memory.buffer, extents, 4);
    box.fill(0);
    hb.hb_font_get_glyph_extents(font, glyph, extents);
    rows[point] = [hb.hb_font_get_glyph_h_advance(font, glyph), box[1], box[1] + box[3]];
  }
}
process.stdout.write(JSON.stringify(table));
