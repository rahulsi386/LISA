const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { escapeXml: esc } = require("./typography");
const { PALETTE } = require("./style");

function resolveIcons(model, manifest, manifestPath) {
  const normalize = value => String(value).toLowerCase().replace(/[^a-z0-9]/g, "");
  const definitions = new Map(manifest.icons.map(icon => [icon.key, icon]));
  if (definitions.size !== manifest.icons.length) throw new Error("Duplicate resolved icon key");
  const aliases = new Map(Object.entries(manifest.aliases || {}).map(([a, k]) => [normalize(a), k]));
  const root = fs.realpathSync(path.dirname(path.resolve(manifestPath)));
  const cache = new Map();

  function verifiedArt(icon) {
    if (cache.has(icon.key)) return cache.get(icon.key);
    if (!icon.file || path.isAbsolute(icon.file) || path.win32.isAbsolute(icon.file) ||
        !["image/svg+xml", "image/png"].includes(icon.mediaType) || !/^[a-f0-9]{64}$/i.test(icon.sha256))
      throw new Error(`Invalid verified artwork metadata: ${icon.key}`);
    const file = fs.realpathSync(path.resolve(root, icon.file));
    const relative = path.relative(root, file);
    if (!relative || relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative))
      throw new Error(`Artwork must stay inside the resolved manifest directory: ${icon.key}`);
    const bytes = fs.readFileSync(file);
    const sha256 = crypto.createHash("sha256").update(bytes).digest("hex");
    if (sha256 !== icon.sha256.toLowerCase()) throw new Error(`Artwork SHA-256 mismatch: ${icon.key}`);
    const art = { verified: true, file: icon.file, mediaType: icon.mediaType, sha256,
      uri: `data:${icon.mediaType};base64,${bytes.toString("base64")}` };
    cache.set(icon.key, art);
    return art;
  }

  return new Map(model.components.map(component => {
    const requestedKey = component.iconKey;
    const resolved = definitions.get(requestedKey) || definitions.get(aliases.get(normalize(requestedKey)));
    const entry = resolved || definitions.get("generic-component");
    const product = component.productService || component.name;
    const displayName = (resolved && resolved.key !== "generic-component" &&
      (resolved.originalProductName || resolved.displayName || resolved.productName)) || product;
    const record = { key: entry?.key || "generic-component", requestedKey, displayName,
      source: entry?.sourcePack || entry?.sourceUrl || null };
    if (resolved?.official === true)
      return [component.id, { ...record, ...verifiedArt(resolved), reason: null }];
    if (entry && (entry.file !== null || entry.official !== false))
      throw new Error(`Fallback artwork must be explicitly non-official with file=null: ${entry.key}`);
    const reason = resolved?.reason || entry?.reason || `No verified artwork for ${product}`;
    return [component.id, { ...record, verified: false, file: null, mediaType: null, sha256: null, reason }];
  }));
}

function artwork(icon, x, y, size) {
  const attrs = `data-icon-key="${esc(icon.key)}"`;
  if (icon.verified) return `<image ${attrs} data-sha256="${icon.sha256}" href="${icon.uri}" ` +
    `x="${x}" y="${y}" width="${size}" height="${size}" preserveAspectRatio="xMidYMid meet"/>`;
  const tone = PALETTE.slate;
  return `<g data-kind="generic-icon" ${attrs} data-reason="${esc(icon.reason)}" ` +
    `transform="translate(${x} ${y}) scale(${size / 24})"><title>${esc(icon.displayName)}: ` +
    `generic artwork — ${esc(icon.reason)}</title><rect x="2" y="2" width="20" height="20" rx="4" ` +
    `fill="${tone.fill}" stroke="${tone.border}"/><path d="M7 8h10M7 12h10M7 16h6" ` +
    `fill="none" stroke="${tone.line}"/></g>`;
}

function iconRows(model, icons) {
  return model.components.map(c => {
    const { file, uri, ...info } = icons.get(c.id);
    return { component: c.name, componentId: c.id, icon: file ? path.basename(file) : null, ...info };
  });
}

function disclosures(rows) {
  const missing = rows.filter(r => !r.verified);
  if (!missing.length) return "";
  return `<section id="artwork-disclosure"><h2>Missing product artwork</h2>` +
    `<p>These components use a generic symbol, not an official product icon.</p><ul>` +
    missing.map(r => `<li><strong>${esc(r.displayName)}</strong> (${esc(r.component)}): ${esc(r.reason)}</li>`).join("") +
    `</ul></section>`;
}

module.exports = { resolveIcons, artwork, iconRows, disclosures };
