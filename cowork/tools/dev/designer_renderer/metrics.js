// Only numeric layout measurements ship. The viewer shapes and paints native SVG text.
class FontMetrics {
  measure(value, size = 14, weight = 400) {
    const metrics = LAYOUT_METRICS.weights[weight];
    if (!metrics) throw new Error(`No layout metrics for font weight ${weight}`);
    let advance = 0, top = 0, bottom = 0;
    for (const ch of String(value).normalize("NFC")) {
      const m = metrics[ch.codePointAt(0)];
      if (!m) throw new Error(`No layout metrics for character ${ch}`);
      advance += m[0];
      top = Math.max(top, m[1]);
      bottom = Math.min(bottom, m[2]);
    }
    const scale = size / LAYOUT_METRICS.units;
    return { x: 0, y: -top * scale, width: advance * scale, height: (top - bottom) * scale };
  }

  fontFace() {
    return "<style>text{font-optical-sizing:none;font-kerning:normal;white-space:pre}</style>";
  }
}
