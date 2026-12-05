// A GeoJSON layer colored by one of its properties (FIA plots by species):
// viz.classProperty names it, and class_values and class_palette pair each
// value with a color (as for an Earth Engine vector; the legend is the
// layer's own, made with it). Features of no class keep the layer's style.
//
// Or by a number (carbon per acre at each plot): viz.colorProperty names it,
// and min, max and palette stretch it over a color ramp, as for a raster.
// Features with no number keep the layer's style.

const hex = (c) => "#" + String(c).replace(/^#/, "");

const given = (v) => v !== undefined && v !== null;

// The viz's coloring, made once per viz (3D asks it for every feature):
// {prop, colorOf(value) -> "#rrggbb" or undefined}, or null when it colors
// by nothing
const COLORS = new WeakMap();
function coloringOf(viz) {
  if (!viz) return null;
  if (!COLORS.has(viz)) {
    let c = null;
    if (given(viz.classProperty)) {
      const colors = makeColors(viz);
      c = { prop: viz.classProperty, colorOf: (v) => colors.get(String(v)) };
    } else if (given(viz.colorProperty)) {
      c = { prop: viz.colorProperty, colorOf: rampColors(viz) };
    }
    COLORS.set(viz, c);
  }
  return COLORS.get(viz);
}

// A number's color along the viz's palette from min to max, in 256 steps
// (so a few hundred styles at most, however many features). Charts color
// classes ranked by the number with it too (engine/featurechart.js).
const STEPS = 256;
export function rampColors(viz) {
  const pal = (Array.isArray(viz.palette) ? viz.palette : String(viz.palette || "").split(","))
    .map((c) => String(c).trim().replace(/^#/, "")).filter(Boolean);
  const rgb = (pal.length ? pal : ["000000", "ffffff"]).map((h) => [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)));
  const lo = Number(viz.min);
  const hi = Number(viz.max);
  const table = [];
  for (let k = 0; k < STEPS; k++) {
    const t = (k / (STEPS - 1)) * (rgb.length - 1);
    const i = Math.min(rgb.length - 2, Math.floor(t));
    const f = rgb.length > 1 ? t - i : 0;
    const a = rgb[Math.max(0, i)];
    const b = rgb[Math.min(rgb.length - 1, i + 1)];
    table.push("#" + a.map((x, j) => Math.round(x + (b[j] - x) * f).toString(16).padStart(2, "0")).join(""));
  }
  return (v) => {
    if (!given(v) || v === "") return undefined;
    const x = Number(v);
    if (!Number.isFinite(x)) return undefined;
    const t = hi > lo ? (x - lo) / (hi - lo) : 0;
    return table[Math.max(0, Math.min(STEPS - 1, Math.round(t * (STEPS - 1))))];
  };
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
// it is asked for every feature of every tile. Null when the viz colors by
// nothing (no classProperty or colorProperty).
export function classStyler(viz) {
  const coloring = coloringOf(viz);
  if (!coloring) return null;
  const { prop, colorOf } = coloring;
  let base = null;
  let styled = new Map();
  return (part, zoom, style) => {
    const v = part && part.props ? part.props[prop] : undefined;
    const color = given(v) ? colorOf(v) : undefined;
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
  const coloring = coloringOf(viz);
  if (!coloring) return null;
  const v = feature && feature.properties ? feature.properties[coloring.prop] : undefined;
  const c = given(v) ? coloring.colorOf(v) : undefined;
  if (!c) return null;
  const h = c.slice(1);
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
}
