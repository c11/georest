// A tile layer drawn on a ramp of your own (viz.recolor, set by georest when
// a viz gives palette, min and max over a service that publishes the value
// behind each of its colors, as NASA GIBS does in viz.colorValues): each
// pixel's color is read back to its value and drawn on viz.palette from
// viz.min to viz.max. Colors with no value (no data, cloud, night) and colors
// the service never published are left transparent. Query and Chart area
// read the service's own tiles, through the same colorValues, so they answer
// with the values.
import { publishedValues } from "./tilequery.js";
import { parsePalette } from "./tilechart.js";

const given = (v) => v !== undefined && v !== null && v !== "";

// recolor(data): rewrites a tile's RGBA pixels in place; null when the viz
// asks for no recoloring or lacks what it needs.
export function recolorer(viz) {
  if (!viz || viz.recolor !== true) return null;
  const ramp = parsePalette(viz.palette);
  const lo = Number(viz.min);
  const hi = Number(viz.max);
  if (!ramp.length || !given(viz.min) || !given(viz.max) || !Number.isFinite(lo) || !Number.isFinite(hi)) return null;
  const published = publishedValues(viz);
  if (![...published.values()].some((p) => !p.nodata)) return null;
  const colorOf = (v) => {
    const t = hi > lo ? Math.min(1, Math.max(0, (v - lo) / (hi - lo))) : 0;
    if (ramp.length === 1) return ramp[0];
    const x = t * (ramp.length - 1);
    const i = Math.min(ramp.length - 2, Math.floor(x));
    const f = x - i;
    return ramp[i].map((c, j) => Math.round(c + (ramp[i + 1][j] - c) * f));
  };
  // each published color's new color, made once; null: transparent
  const memo = new Map();
  const lookup = (key) => {
    if (!memo.has(key)) {
      const p = published.get(key);
      memo.set(key, p && !p.nodata && Number.isFinite(p.value) ? colorOf(p.value) : null);
    }
    return memo.get(key);
  };
  return (data) => {
    for (let k = 0; k < data.length; k += 4) {
      if (data[k + 3] === 0) continue;
      const c = lookup((data[k] << 16) | (data[k + 1] << 8) | data[k + 2]);
      if (!c) {
        data[k + 3] = 0;
        continue;
      }
      data[k] = c[0];
      data[k + 1] = c[1];
      data[k + 2] = c[2];
    }
  };
}

// A tile url function whose tiles the overlay (engine/tiles.js) recolors:
// its answers become {url, block?, recolor}. The function as it is when
// there is nothing to recolor.
export function withRecolor(urlFor, recolor) {
  if (!recolor) return urlFor;
  return (coord, zoom) => {
    const u = urlFor(coord, zoom);
    if (!u) return u;
    return typeof u === "object" ? { ...u, recolor } : { url: u, recolor };
  };
}
