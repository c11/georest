// Tile time lapses: one XYZ template per frame (Map.addTimeLapse with tile
// templates), played by engine/timelapse.js through its frame loader
// contract {prepare(), years(), frame(i), queryTarget()}. Chart area reads
// the same templates (engine/tilechart.js).
import { legendFor } from "./viz.js";
import { recolorer, withRecolor } from "./recolor.js";

// Web Mercator's half width, in meters.
const HALF = 20037508.342789244;

// A map tile's box in Web Mercator meters, "west,south,east,north": what a
// WMS GetMap per tile asks for.
export function tileBox3857(x, y, z) {
  const size = (2 * HALF) / Math.pow(2, z);
  const w = -HALF + x * size;
  const n = HALF - y * size;
  return `${w},${n - size},${w + size},${n}`;
}

// A template's tile URL: {z}, {x} and {y} filled in (every occurrence), and
// {bbox-epsg-3857} (or {bbox}, the same) the tile's box in Web Mercator. The
// function keeps its template (fn.template): Chart area asks a WMS for one
// image over the whole area with it (engine/tilechart.js).
export const templateUrl = (tmpl) => {
  const fill = (c, z) => {
    let u = String(tmpl).split("{z}").join(z).split("{x}").join(c.x).split("{y}").join(c.y);
    if (u.indexOf("{bbox") > -1) {
      const box = tileBox3857(Number(c.x), Number(c.y), Number(z));
      u = u.split("{bbox-epsg-3857}").join(box).split("{bbox}").join(box);
    }
    return u;
  };
  fill.template = String(tmpl);
  return fill;
};

// Past maxZoom a tile server has no tiles: the map tile shows its piece of
// the maxZoom tile holding it, scaled up (engine/tiles.js block tiles).
export function overzoom(urlFor, maxZoom) {
  const mz = Number(maxZoom);
  if (maxZoom === undefined || maxZoom === null || !Number.isFinite(mz)) return urlFor;
  return (c, z) => {
    if (z <= mz) return urlFor(c, z);
    const k = 2 ** (z - mz);
    const px = Math.floor(c.x / k);
    const py = Math.floor(c.y / k);
    return { url: urlFor({ x: px, y: py }, mz), block: { size: 256 * k, x: (c.x - px * k) * 256, y: (c.y - py * k) * 256 } };
  };
}

// A tile layer's frames: [{label, urlFor(coord, zoom), template}]. A time
// lapse's item is [{label, url}]; a single tile layer is one frame with no
// label. template: the URL template, when known (null for a function made
// some other way).
export function framesOf(layer) {
  const item = layer && layer.item;
  const frame = (label, u, service) => {
    const urlFor = typeof u === "function" ? u : templateUrl(u);
    const f = { label, urlFor, template: typeof urlFor.template === "string" ? urlFor.template : null };
    // a service the frame names (its metadata): Query asks it about the frame on the map
    if (typeof service === "string" && service) f.service = service;
    return f;
  };
  if (Array.isArray(item)) return item.map((f) => frame(String(f.label), f.url, f.service));
  if (typeof item === "function" || typeof item === "string") return [frame(null, item)];
  return [];
}

export function tileFrameLoader(engine, layer) {
  const frames = framesOf(layer);
  const viz = { ...(layer.viz || {}), layerType: "tileMapService" };
  const maxZoom = Number.isFinite(Number(viz.maxZoom)) ? Number(viz.maxZoom) : 15;
  const recolor = recolorer(viz);
  // the frame shown now, for the Query tool
  const shown = () => {
    const l = engine.store && engine.store.get().layers.find((x) => x.id === layer.id);
    const i = l && l.timelapse && Number.isInteger(l.timelapse.frame) ? l.timelapse.frame : 0;
    return frames[Math.min(Math.max(i, 0), frames.length - 1)];
  };
  return {
    // a tile server is quick, but a long time lapse is many tiles: the frame
    // shown and the next two are on the map, as an ArcGIS time lapse's
    prefetch: 2,
    async prepare() {
      return { legend: legendFor(viz, layer.name), viz };
    },
    async years() {
      if (!frames.length) throw new Error(`${layer.name} has no frames to play.`);
      return frames.map((f) => f.label);
    },
    // drawn past maxZoom from the maxZoom tiles, as a tile layer, and on the
    // viz's own ramp when it asks for one (engine/recolor.js)
    async frame(i) {
      return withRecolor(overzoom(frames[i].urlFor, maxZoom), recolor);
    },
    // the Query tool reads the frame on the map, and every frame for a series
    async queryTarget() {
      if (!frames.length) return null;
      return { type: "tileMapService", item: (c, z) => shown().urlFor(c, z), viz, frames, shown: () => frames.indexOf(shown()) };
    },
  };
}
