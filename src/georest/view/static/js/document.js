import { templateUrl } from "./engine/tileframes.js";

// The map document (georest.view._document): a map as plain data, applied
// through the Map API, so every layer kind the viewer draws works the same
// from a document as from a map script. Nothing in a document runs as code:
// layers are typed data, and commands are names from a fixed list.

// The map commands a document may ask for (georest.view._document.COMMANDS;
// tests/view/test_document.py checks the two lists match).
export const COMMANDS = [
  "centerObject", "setCenter", "setTitle", "setDefaultWorkloadTag",
  "turnOnInspector", "turnOffInspector",
  "turnOnAutoAreaCharting", "turnOffAutoAreaCharting",
  "turnOnUserDefinedAreaCharting", "turnOffUserDefinedAreaCharting",
  "turnOnSelectionAreaCharting", "turnOffSelectionAreaCharting",
  "turnOnTimeSeriesCharting", "turnOffTimeSeriesCharting",
  "hideSelectLayerAreaCharting", "showSelectLayerAreaCharting",
  "setQueryCRS", "setQueryScale", "setQueryTransform", "setQueryPrecision",
  "setQueryDateFormat", "setQueryBoxColor", "showSpinner", "hideSpinner",
  "turnOffAllLayers", "turnOnAllLayers",
  "setGlobal", "setProperty", "mapSetZoom", "synchronousCenterObject",
  "populateChartLayerSelect",
];
const PROPERTIES = ["canReorderLayers", "turnOffLayersWhenTimeLapseIsOn"];

// The document's URL from the page's ?doc= (resolved against the page's own
// address, so a path relative to the page works behind a path prefix), only
// when it is on the page's own origin (a map is never read from another
// site); else null.
export function documentUrl(search, pageUrl) {
  const v = new URLSearchParams(search).get("doc");
  if (!v) return null;
  try {
    const u = new URL(v, pageUrl);
    return u.origin === new URL(pageUrl).origin ? u.href : null;
  } catch (e) {
    return null;
  }
}

const withOpacity = (viz, layer) => (typeof layer.opacity === "number" ? { ...viz, opacity: layer.opacity } : viz);

// A COG layer's tile URL: the view server's tiles for a source id.
const cogUrl = (base, id) => `${base}/cog/${encodeURIComponent(id)}/{z}/{x}/{y}.png`;
// A tile an exported page did not bake (it was empty): one transparent pixel.
export const NO_TILE = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";
// A COG frame's tiles: baked inline ({"z/x/y": data URI}), baked in a folder
// (a template), or the view server's.
function cogFrameUrl(f, base) {
  const b = f.baked;
  if (b && b.tiles) return (c, z) => b.tiles[`${z}/${c.x}/${c.y}`] || NO_TILE;
  if (b && b.url) return String(b.url);
  if (base && f.id) return cogUrl(base, f.id);
  throw new Error("This COG layer's tiles come from georest's view server, which this page cannot reach.");
}
const fillTemplate = templateUrl;
// A tile archive's tiles (PMTiles, MBTiles): baked inline, baked in a folder,
// or the view server's.
function archiveUrl(src, base) {
  const b = src.baked;
  if (b && b.tiles) return (c, z) => b.tiles[`${z}/${c.x}/${c.y}`] || NO_TILE;
  if (b && b.url) return templateUrl(String(b.url));
  if (base && src.id) return templateUrl(`${base}/pmtiles/${encodeURIComponent(src.id)}/{z}/{x}/{y}`);
  throw new Error("This tile archive's tiles come from georest's view server, which this page cannot reach.");
}

function addOne(api, layer, doc) {
  const viz = withOpacity({ ...(layer.viz || {}) }, layer);
  const src = layer.source || {};
  const name = layer.name;
  const visible = layer.visible !== false;
  const t = layer.type;
  if (t === "ee.timelapse") return api.addSerializedTimeLapse(src.serialized, viz, name, visible);
  if (t === "ee.select") return api.addSerializedSelectLayer(src.serialized, viz, name, visible);
  if (t === "ee.areaChart") return api.areaChart.addSerializedLayer(src.serialized, viz, name, visible);
  if (t.startsWith("ee.")) return api.addSerializedLayer(src.serialized, viz, name, visible);
  if (t === "geojson") {
    // GeoJSON by URL is loaded by the layer engine when the layer is drawn
    const item = src.geojson || (src.url ? { geojsonUrl: String(src.url) } : null);
    if (!item) throw new Error("A GeoJSON layer needs geojson or url in its source.");
    return api.addLayer(item, { ...viz, layerType: "geoJSONVector" }, name, visible);
  }
  if (t === "geojson.timelapse") {
    if (!Array.isArray(src.frames) || !src.frames.length) throw new Error("A GeoJSON time lapse needs frames in its source.");
    return api.addGeoJsonTimeLapse(src.frames, viz, name, visible);
  }
  if (t === "xyz") {
    // {z}/{x}/{y}, or a tile's box ({bbox-epsg-3857}: a WMS GetMap per tile)
    const urlFor = templateUrl(String(src.url));
    return api.addLayer(urlFor, { ...viz, layerType: "tileMapService", maxZoom: src.maxZoom === undefined ? viz.maxZoom : src.maxZoom }, name, visible);
  }
  if (t === "xyz.timelapse") {
    if (!Array.isArray(src.frames) || !src.frames.length) throw new Error("A tile time lapse needs frames in its source.");
    return api.addTileTimeLapse(src.frames, { ...viz, maxZoom: src.maxZoom === undefined ? viz.maxZoom : src.maxZoom }, name, visible);
  }
  if (t === "cog" || t === "cog.timelapse") {
    // tiles from the view server (cog.base), or baked into an exported page
    const base = doc && doc.cog && doc.cog.base ? String(doc.cog.base).replace(/\/$/, "") : null;
    const frames = t === "cog" ? [{ label: name, id: src.id, baked: src.baked }] : src.frames || [];
    if (!frames.length) throw new Error("A COG time lapse needs frames in its source.");
    const urls = frames.map((f) => cogFrameUrl(f, base));
    const cog = { base, ids: frames.map((f) => f.id), labels: frames.map((f) => String(f.label)) };
    // baked tiles stop at the zoom baked; past it they are drawn scaled up
    const baked = frames[0].baked;
    const maxZoom = baked && baked.maxZoom !== undefined ? baked.maxZoom : src.maxZoom === undefined ? viz.maxZoom : src.maxZoom;
    if (t === "cog") {
      const urlFor = typeof urls[0] === "function" ? urls[0] : fillTemplate(urls[0]);
      return api.addLayer(urlFor, { ...viz, layerType: "tileMapService", maxZoom, cog }, name, visible);
    }
    return api.addTileTimeLapse(frames.map((f, i) => ({ label: String(f.label), url: urls[i] })), { ...viz, maxZoom, cog }, name, visible);
  }
  if (t === "tilearchive") {
    // a raster PMTiles or MBTiles archive: a tile layer whose Query and Chart
    // area read the tile colors, as for any tile layer
    const base = doc && doc.cog && doc.cog.base ? String(doc.cog.base).replace(/\/$/, "") : null;
    const urlFor = archiveUrl(src, base);
    const baked = src.baked;
    const maxZoom = baked && baked.maxZoom !== undefined ? baked.maxZoom : src.maxZoom === undefined ? viz.maxZoom : src.maxZoom;
    return api.addLayer(urlFor, { ...viz, layerType: "tileMapService", maxZoom }, name, visible);
  }
  if (t === "lidar.points") {
    // each view's points from the view server (cog.base), drawn by deck.gl
    const base = doc && doc.cog && doc.cog.base ? String(doc.cog.base).replace(/\/$/, "") : null;
    return api.addLayer({ lidar: { base, id: src.id, bounds: src.bounds } }, { ...viz, layerType: "lidarPoints", canAreaChart: viz.canAreaChart !== false }, name, visible);
  }
  if (t === "vector") {
    // a vector file served by the view server as a feature layer (one view at a time)
    const base = doc && doc.cog && doc.cog.base ? String(doc.cog.base).replace(/\/$/, "") : "";
    if (!src.id) throw new Error("A vector layer needs its id in its source.");
    return api.addEsriLayer(`${base}/vector/${src.id}/FeatureServer/0`, { ...viz, esriKind: "esri.feature", esri: { ...(viz.esri || {}) } }, name, visible);
  }
  if (t.startsWith("esri.")) {
    return api.addEsriLayer(src.url, { ...viz, esriKind: t === "esri.timelapse" ? viz.esriKind : t, esri: { ...(src.options || {}), ...(viz.esri || {}) }, timelapse: t === "esri.timelapse" }, name, visible);
  }
  throw new Error(`layer type ${t} is not one geoView draws`);
}

function runCommand(target, name, args) {
  const api = target.api;
  if (name === "setGlobal") return api.setGlobal(args[0], args[1]);
  if (name === "setProperty") {
    if (PROPERTIES.indexOf(args[0]) > -1) api[args[0]] = args[1];
    return;
  }
  if (name === "mapSetZoom") return target.map && target.map.setZoom(args[0]);
  if (name === "populateChartLayerSelect") return api.areaChart.populateChartLayerSelect();
  if (name === "synchronousCenterObject") return (target.synchronousCenterObject || api.synchronousCenterObject)(...args);
  if (typeof api[name] === "function") return api[name](...args);
}

// applyDocument(target, doc, {notify}) -> {layers, skipped}. target: {api
// (createMapApi), map (the Google map, for mapSetZoom),
// synchronousCenterObject, setAuthProxy(url), setBrand({name, accent, logo})}.
export function applyDocument(target, doc, opts = {}) {
  const notify = opts.notify || (() => {});
  const api = target.api;
  let layers = 0;
  let skipped = 0;
  const ee = doc.ee || null;
  if (ee && ee.authProxyAPIURL && target.setAuthProxy) target.setAuthProxy(ee.authProxyAPIURL);
  if (ee && ee.workloadTag !== undefined && ee.workloadTag !== null) api.setDefaultWorkloadTag(ee.workloadTag);
  if (doc.title) api.setTitle(doc.title);
  if (target.setProxy) target.setProxy(doc.proxy || null);
  if (doc.brand && doc.brand.name && target.setBrand) {
    const brand = { name: String(doc.brand.name), accent: doc.brand.accent ? String(doc.brand.accent) : "" };
    if (doc.brand.logo) brand.logo = String(doc.brand.logo);
    target.setBrand(brand);
  }
  (doc.layers || []).forEach((layer) => {
    try {
      addOne(api, layer, doc);
      layers++;
    } catch (e) {
      skipped++;
      notify(`${layer.name || layer.id || "A layer"} was not added: ${e && e.message ? e.message : e}`);
    }
  });
  const view = doc.view;
  if (view && Array.isArray(view.center)) api.setCenter(view.center[0], view.center[1], view.zoom);
  else if (view && Array.isArray(view.bounds)) {
    const [w, s, e, n] = view.bounds;
    runCommand(target, "synchronousCenterObject", [{ type: "Polygon", coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] }]);
  }
  const refused = new Set();
  (doc.commands || []).forEach((c) => {
    const [name, ...args] = Array.isArray(c) ? c : [];
    if (COMMANDS.indexOf(name) === -1) {
      if (!refused.has(name)) notify(`This map asked for ${name}, which geoView does not run.`);
      refused.add(name);
      return;
    }
    try {
      runCommand(target, name, args);
    } catch (e) {
      notify(`The map command ${name} failed: ${e && e.message ? e.message : e}`);
    }
  });
  return { layers, skipped };
}
