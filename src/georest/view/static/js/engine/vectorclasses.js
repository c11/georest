// A GeoJSON layer colored by one of its properties (FIA plots by species):
// viz.classProperty names it, and class_values and class_palette pair each
// value with a color (as for an Earth Engine vector; the legend is the
// layer's own, made with it). Features of no class keep the layer's style.
//
// Or by a number (carbon per acre at each plot): viz.colorProperty names it,
// and min, max and palette stretch it over a color ramp, as for a raster.
// Features with no number keep the layer's style.

// "#rrggbb" from a color given as rrggbb, rgb (F00), with or without "#"
const hex = (c) => {
  const s = String(c).trim().replace(/^#/, "");
  return "#" + (/^[0-9a-f]{3}$/i.test(s) ? s.replace(/./g, (x) => x + x) : s).toLowerCase();
};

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
    .map((c) => String(c).trim()).filter(Boolean).map((c) => hex(c).slice(1));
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

// A look of its own for some values of one field: viz.styles ({value:
// {strokeColor, strokeWeight, strokeOpacity, fillColor, fillOpacity}}) for
// the values of viz.styleProperty (else the classProperty), drawn over the
// class or ramp color. One layer of counties can then outline the ones too
// uncertain to report, or draw the ones with no estimate as an outline only,
// instead of a layer for each. Null when the viz has none.
const STYLE_KEYS = ["strokeColor", "strokeWeight", "strokeOpacity", "fillColor", "fillOpacity"];
function stylesOf(viz) {
  const prop = given(viz.styleProperty) ? viz.styleProperty : viz.classProperty;
  if (!viz.styles || typeof viz.styles !== "object" || !given(prop)) return null;
  const byValue = new Map();
  Object.keys(viz.styles).forEach((k) => {
    const s = viz.styles[k] || {};
    const out = {};
    STYLE_KEYS.forEach((key) => {
      if (!given(s[key])) return;
      out[key] = key === "strokeColor" || key === "fillColor" ? hex(s[key]) : Number(s[key]);
    });
    byValue.set(String(k), out);
  });
  return { prop, byValue };
}

// A styleFor(part, zoom, style) for engine/vectortiles.js: a part's style
// in its class's color (the layer's weights and opacities kept), with its
// styles value's look over it, or the layer's style as is. The same object
// each time for a class and style, as it is asked for every feature of
// every tile. Null when the viz colors by nothing (no classProperty,
// colorProperty or styles). A value's own opacities fade with the layer's
// opacity slider, as the layer's stroke does.
export function classStyler(viz) {
  const coloring = coloringOf(viz);
  const styles = viz ? stylesOf(viz) : null;
  if (!coloring && !styles) return null;
  const baseStroke = viz && given(viz.strokeOpacity) ? Number(viz.strokeOpacity) : 1;
  let base = null;
  let styled = new Map();
  return (part, zoom, style) => {
    const props = part && part.props ? part.props : {};
    const v = coloring ? props[coloring.prop] : undefined;
    const color = coloring && given(v) ? coloring.colorOf(v) : undefined;
    const sv = styles ? props[styles.prop] : undefined;
    const own = styles && given(sv) ? styles.byValue.get(String(sv)) : undefined;
    if (!color && !own) return style;
    if (style !== base) {
      base = style;
      styled = new Map();
    }
    const key = (color || "") + "|" + (own ? String(sv) : "");
    if (!styled.has(key)) {
      const st = color ? { ...style, strokeColor: color, fillColor: color } : { ...style };
      if (own) {
        const now = given(style.strokeOpacity) ? Number(style.strokeOpacity) : 1;
        const fade = baseStroke > 0 ? now / baseStroke : 1;
        Object.keys(own).forEach((k) => {
          st[k] = k === "strokeOpacity" || k === "fillOpacity" ? Math.min(1, own[k] * fade) : own[k];
        });
      }
      styled.set(key, st);
    }
    return styled.get(key);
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
