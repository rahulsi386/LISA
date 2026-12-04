"""Build the offline Cowork SVG renderer from the upstream solution-designer skill.

Write build_renderer(source) to scripts/design-renderer.cjs. It needs sibling
layout_engine.py and source_artifacts.py. No runtime font file is required.
Invoke: node design-renderer.cjs MODEL_PATH RUN_DIRECTORY PROFILE
(Balanced, Spacious or Wide). LISA_PYTHON names the Python interpreter, default
python. The run directory must already contain the matching validated Draw.io,
Mermaid and source-report.json. A successful CLI prints an artifact-path JSON
object; failures exit 2 with diagnostics and do not produce a success manifest.

The vendor core is dist/harfbuzz.wasm from npm harfbuzzjs@1.4.0, unchanged.
Tarball SHA-512 (base64):
3KrygnLb4ESsntxvxZA7RhJy2Ci47GdXWC8fl9HwPHNEOUDXUNv5M+x/TiBkXKjUz6jz/CRJOL2Ksgq8V3UdKw==
Upstream built HarfBuzz 14.2.1 using Emscripten 4.0.13; notices travel in the
build tools. Neither build nor execution downloads or installs software.
"""

import hashlib
import json
import subprocess
from pathlib import Path


HERE = Path(__file__).resolve().parent
WASM_SHA256 = "64c8f422b7d31120ab010da3bba7cc248bf721dcd8be331a5b17971b7897f4b9"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _at(text: str, marker: str) -> int:
    if text.count(marker) != 1:
        raise ValueError(f"Upstream composition boundary missing or ambiguous: {marker!r}")
    return text.index(marker)


def _replace(text: str, old: str, new: str) -> str:
    _at(text, old)
    return text.replace(old, new, 1)


def _span(text: str, start: str, end: str, new: str) -> str:
    lo, hi = _at(text, start), _at(text, end)
    if lo >= hi:
        raise ValueError(f"Upstream composition boundaries out of order: {start!r}, {end!r}")
    return text[:lo] + new + text[hi:]


def _typography(source: Path) -> str:
    upstream = _read(source / "renderer" / "typography.js")
    escape = upstream[_at(upstream, "function escapeXml("):_at(upstream, "class Typography {")]
    wrap = upstream[_at(upstream, "  wrap(text, "):_at(upstream, "  fontFace(markup)")]
    wasm = (HERE / "vendor" / "harfbuzz.wasm").read_bytes()
    if hashlib.sha256(wasm).hexdigest() != WASM_SHA256:
        raise ValueError("Vendored HarfBuzz core does not match the pinned build")
    font = source / "renderer" / "fonts" / "InterVariable.ttf"
    metrics = subprocess.check_output(["node", str(HERE / "measure-font.cjs"), str(font)], encoding="utf-8")
    return (f"const LAYOUT_METRICS = {metrics};\n"
            + _read(HERE / "metrics.js") + "\n" + escape
            + "class Typography extends FontMetrics {\n" + wrap + "}\n"
            + "module.exports = { Typography, escapeXml };\n")


def _business(source: Path) -> str:
    js = _read(source / "renderer" / "business.js")
    js = _replace(js, 'data-role="${card.role}"', 'data-role="${esc(card.role)}"')
    js = _replace(js, 'this.add(`<text x="${round(drawX)}"',
                  'this.add(`<g data-kind="text-box" data-owner="${esc(owner)}" '
                  'data-x="${round(drawX + glyph.x)}" data-y="${round(baseline + glyph.y)}" '
                  'data-width="${round(glyph.width)}" data-height="${round(glyph.height)}">` +\n'
                  '      `<text x="${round(drawX)}"')
    return _system_text(_replace(js, '${esc(value)}</text>`);', '${esc(value)}</text></g>`);'), "round")


def _system_text(js, rounding):
    return _replace(js, 'font-family="Inter"', 'font-family="Arial, Helvetica, sans-serif" '
                    'lengthAdjust="spacingAndGlyphs" textLength="${' + rounding + '(glyph.width)}"')


def _preview(source: Path) -> str:
    js = _read(source / "renderer" / "preview.js")
    js = _replace(js, '<a href="${file}.png" download>PNG</a>', '')
    js = _replace(js, 'src="${file}.png"',
                  'src="data:image/svg+xml;base64,${Buffer.from(options[diagram.id].svg, "utf8").toString("base64")}"')
    js = _replace(js, "Keep the review with its diagrams.", "Viewing and downloads")
    js = _replace(js, "This page loads the three diagrams from sibling files. Move or share the artifact folder "
                  "as a unit; no JavaScript, server or network access is required.",
                  "All three diagrams are embedded in this page. To use the Open SVG, Mermaid and Draw.io links, "
                  "download the whole folder and keep the files together.")
    js = _replace(js, '${message.order ?? index + 1}', '${text(message.order ?? index + 1)}')
    # Keep upstream's restrictive, script-free CSP and native HTML/CSS controls.
    js = _replace(js, 'content="light"', 'content="light dark"')
    return _span(js, "  <style>\n", "  </style>", "  <style>\n" + _read(HERE / "review.css") + "\n")


def _text_only_cards(js):
    js = _span(js, "  image(icon,", "  arrow(points,", "")
    js = _span(js, '      { text: "Official Microsoft icon"', "    let x = 82;", "    ];\n")
    js = _span(js, "      if (slot.icon)", "        const tone = PALETTE[slot.card]", "      if (slot.card) {\n")
    js = _span(js, "function resolveIcons(", "function memberNames(", "")
    js = _span(js, "  const iconSize =", "  const title = typography.wrap", "  const titleWidth = width - 48;\n")
    js = _span(js, "  const titleHeight = Math.max(iconSize,", "  const legacy =",
               "  const titleHeight = title.length * titleLeading + productLines.length * 20;\n")
    js = _replace(js, "  if (!icon.verified) nextY += 16;\n", "")
    js = _span(js, "function productCaption(", "function renderCard(", """\
function productCaption(component) {
  const service = component.productService?.trim();
  return service && !component.name.toLowerCase().includes(service.toLowerCase()) ? service : "";
}

""")
    js = _span(js, "  drawing.image(card.icon,", "  // The product name", "")
    js = _replace(js, '  if (!card.icon.verified) drawing.text("Generic component", card.x + 24, card.y + card.height - 13,\n'
                  '    11, THEME.muted, 400, c.id);\n', "")
    js = _span(js, "    drawing.image(icons.get(c.id)", "    drawing.text(header.codeLine,", "")
    js = _replace(js, "box.x + 38, top + 29", "box.x + 12, top + 29")
    js = _replace(js, "+ 62 < header.width", "+ 36 < header.width")
    js = _replace(js, "  const icons = resolveIcons(model, readJson(args.icons), args.icons);\n", "")
    js = _span(js, "    icons: model.components.map(c => ({", "    referenceSources:", "")
    return (js.replace("card.x + card.iconSize + 34", "card.x + 24")
            .replace(", icon = {}, annotations", ", annotations")
            .replace("metadata, iconSize, hero, icon, code", "metadata, hero, code")
            .replace("productCaption(component, icon)", "productCaption(component)")
            .replace("productCaption(c, card.icon)", "productCaption(c)")
            .replace("productCaption(c, icons.get(c.id))", "productCaption(c)")
            .replace("compact, icons.get(c.id), scopes", "compact, scopes")
            .replace(", icons, ", ", ").replace("ZONE, ICON }", "ZONE }"))


def _generator(source: Path) -> str:
    js = _read(source / "renderer" / "generate.js")
    for attr, value in (("data-component-kind", "c.kind"), ("data-parent", "c.layer"),
                        ("data-implementation-status", "c.implementationStatus"),
                        ("data-implementation-mode", "edge.implementationMode"),
                        ("data-implementation-mode", "row.message.implementationMode"),
                        ("data-id", "region.id"), ("data-id", "id"), ("data-owner", "item.id")):
        js = _replace(js, f'{attr}="${{{value}}}"', f'{attr}="${{esc({value})}}"')
    js = _text_only_cards(js)
    for helper in ("layout_engine.py", "source_artifacts.py"):
        js = _replace(js, f'path.join(__dirname, "..", "scripts", "{helper}")',
                      f'path.join(__dirname, "{helper}")')
    js = _span(js, "  const args = {};", "  const model = readJson(args.model);", """\
  if (argv.length !== 3)
    throw new Error("Usage: node design-renderer.cjs MODEL_PATH RUN_DIRECTORY PROFILE");
  const [modelPath, runDirectory, profile] = argv;
  const args = { model: path.resolve(modelPath), profile };
  if (!Object.hasOwn(PROFILES, profile)) throw new Error("Unknown layout profile (Balanced, Spacious or Wide)");
  const output = path.resolve(runDirectory);
  fs.rmSync(path.join(output, "diagram-manifest.json"), { force: true });
""")
    references = json.loads((source / "resources" / "reference-manifest.json").read_bytes())
    refs = {r["key"]: r["url"] for r in references["sources"]}
    js = _span(js, "  const references = readJson(args.references);", "  const sourceGate =", f"""\
  const referenceUrls = {json.dumps(refs, ensure_ascii=True, sort_keys=True)};
  const sources = model.referenceKeys.map(key => {{
    if (!Object.hasOwn(referenceUrls, key)) throw new Error(`Unknown reference key: ${{key}}`);
    return referenceUrls[key];
  }});
  fs.mkdirSync(output, {{ recursive: true }});
""")
    js = _replace(js, 'return { validation: "not-present", sources: false };',
                  'throw new Error("Missing required editable sources in the candidate run directory");')
    for diagram in ("ba", "sa", "sd"):
        js = _replace(js, f"width: {diagram}.width, height: {diagram}.height }}",
                      f"width: {diagram}.width, height: {diagram}.height, svg: {diagram}.svg }}")
    for key, path in (("businessArchitecture", "baPath"), ("solutionArchitecture", "saPath"),
                      ("sequenceDiagram", "sdPath")):
        js = _replace(js, f"{key}: {path},", f"{key}: path.basename({path}),")
    js = _system_text(js, "number")
    js = _replace(js, 'textMeasurement: "resvg / bundled Inter"', 'textMeasurement: "reference advances / SVG textLength"')
    js = _replace(js, 'font: "Inter", measured: true',
                  'font: "Arial, Helvetica, sans-serif", engine: "SVG textLength", layoutMetrics: "Inter"')
    return js[:_at(js, "if (require.main === module)")] + "module.exports = { main, Typography };\n"


def build_renderer(source: Path) -> bytes:
    """Return one deterministic CommonJS companion; never read sibling installed skills."""
    renderer = source / "renderer"
    modules = {name: _read(renderer / f"{name}.js") for name in ("style", "composition", "quality")}
    modules["style"] = (modules["style"].replace("icon: ICON, ", "").replace(" TYPE, ICON, ", " TYPE, ")
                        .replace("const ICON = Object.freeze({ card: 32, hero: 40 });\n", ""))
    modules.update(typography=_typography(source), business=_business(source),
                   preview=_preview(source), generate=_generator(source))
    bundle = ['"use strict";\nconst modules = {\n']
    for name, body in modules.items():
        bundle.append(f'  "./{name}": function(module, require) {{\n{body}\n  }},\n')
    bundle.append("""};
const cache = new Map();
function load(name) {
  if (!Object.hasOwn(modules, name)) {
    if (!["fs", "path", "child_process", "node:fs", "node:path", "node:crypto"].includes(name))
      throw new Error(`Unknown bundled dependency: ${name}`);
    return require(name);
  }
  if (!cache.has(name)) {
    const module = { exports: {} };
    cache.set(name, module);
    modules[name](module, load);
  }
  return cache.get(name).exports;
}
module.exports = load("./generate");
if (require.main === module) {
  try { module.exports.main(process.argv.slice(2)); }
  catch (error) { process.stderr.write(`${error.message}\\n`); process.exitCode = 2; }
}
""")
    return "".join(bundle).encode("utf-8")
