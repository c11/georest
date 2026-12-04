// A GeoJSON layer colored by one of its properties (FIA plots by species):
// viz.classProperty names it, and class_values and class_palette pair each
// value with a color (as for an Earth Engine vector; the legend is the
// layer's own, made with it). Features of no class keep the layer's style.

const hex = (c) => "#" + String(c).replace(/^#/, "");

// {value as text: "#rrggbb"}, or null without a classProperty; made once
// per viz (3D asks it for every feature)
const COLORS = new WeakMap();
function colorsOf(viz) {
  if (!viz || viz.classProperty === undefined || viz.classProperty === null) return null;
  if (!COLORS.has(viz)) COLORS.set(viz, makeColors(viz));
  return COLORS.get(viz);
}

function makeColors(viz) {
  const values = viz.class_values || [];
  const palette = viz.class_palette || [];
  const out = new Map();
  values.forEach((v, i) => {
    if (palette[i] !== undefined) out.set(String(v), hex(palette[i]));
  });
  return out;
}

// A styleFor(part, zoom, style) for engine/vectortiles.js: a part's style
// in its class's color (the layer's weights and opacities kept), or the
// layer's style as is. The same object each time for a class and style, as
// it is asked for every feature of every tile. Null without classProperty.
export function classStyler(viz) {
  const colors = colorsOf(viz);
  if (!colors) return null;
  const prop = viz.classProperty;
  let base = null;
  let styled = new Map();
  return (part, zoom, style) => {
    const v = part && part.props ? part.props[prop] : undefined;
    const color = v === undefined || v === null ? undefined : colors.get(String(v));
    if (!color) return style;
    if (style !== base) {
      base = style;
      styled = new Map();
    }
    if (!styled.has(color)) styled.set(color, { ...style, strokeColor: color, fillColor: color });
    return styled.get(color);
  };
}

// A GeoJSON feature's class color for deck.gl ([r, g, b]), or null when it
// is of no class (or the viz has none).
export function classColor(viz, feature) {
  const colors = colorsOf(viz);
  if (!colors) return null;
  const v = feature && feature.properties ? feature.properties[viz.classProperty] : undefined;
  const c = v === undefined || v === null ? undefined : colors.get(String(v));
  if (!c) return null;
  const h = c.slice(1);
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
}
