// Small pure helpers shared by the geoView modules.

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

// A layer drawn frame by frame: an Earth Engine timelapse, a time-enabled
// ArcGIS service, or tile templates, one per frame.
export const isTimelapseKind = (kind) => kind === "timelapse" || kind === "esri.timelapse" || kind === "tile.timelapse" || kind === "geojson.timelapse";
export const isTimelapse = (layer) => !!layer && isTimelapseKind(layer.kind);
// A layer that is charted but never drawn, listed or queried: an Earth Engine
// area-chart-only layer, or an ArcGIS layer added with chartOnly.
export const isChartOnly = (layer) => !!layer && (layer.kind === "areaChartOnly" || !!layer.chartOnly);

// A layer whose features are picked as Chart area's area (Select): Earth
// Engine's select layers, and GeoJSON layers flagged selectLayer.
export const isSelectLayer = (layer) => !!layer && (layer.kind === "select" || !!(layer.viz && layer.viz.selectLayer));

export function escapeText(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ESCAPES[c]);
}

const M_PER_MI = 1609.344;
const M_PER_FT = 0.3048;
const M2_PER_ACRE = 4046.8564224;
const M2_PER_SQMI = M_PER_MI * M_PER_MI;

function num(n, digits) {
  return n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function formatLength(meters, units = "metric") {
  if (units === "imperial") {
    const mi = meters / M_PER_MI;
    if (mi < 0.1) return num(meters / M_PER_FT, 0) + " ft";
    return num(mi, 2) + " mi";
  }
  if (meters < 1000) return num(meters, 0) + " m";
  return num(meters / 1000, 2) + " km";
}

export function formatArea(m2, units = "metric", showAs = "area", totalM2 = null) {
  if (showAs === "pct") {
    if (!totalM2) return "n/a";
    return num((m2 / totalM2) * 100, 1) + "%";
  }
  if (units === "imperial") {
    const acres = m2 / M2_PER_ACRE;
    if (acres >= 640 * 10) return num(m2 / M2_PER_SQMI, 1) + " sq mi";
    if (acres < 1) return num(m2 * 10.7639104167, 0) + " sq ft";
    return num(acres, acres >= 100 ? 0 : 1) + " acres";
  }
  const ha = m2 / 10000;
  if (ha >= 100000) return num(m2 / 1e6, 0) + " km²";
  if (ha < 1) return num(m2, 0) + " m²";
  return num(ha, ha >= 100 ? 0 : 1) + " ha";
}

let tokenCounter = 0;

// A newer token makes every older one not current. Used to drop stale async results.
export function requestToken() {
  const id = ++tokenCounter;
  return { id, isCurrent: () => id === tokenCounter };
}

// An independent stream of request tokens: a newer token from the same source
// makes the older ones not current, without touching other sources.
export function tokenSource() {
  let counter = 0;
  return () => {
    const id = ++counter;
    return { id, isCurrent: () => id === counter };
  };
}

const isNumber = (n) => typeof n === "number" && !Number.isNaN(n) && Number.isFinite(n);

// port of 1variables.js smartToFixed: keep at least `precision` decimals, or
// `proportion` of the decimals the number has, whichever is more.
// Non-numbers (strings included, as the original's isNumber) come back as given;
// so do numbers in exponent notation, which the original could not split.
export function smartToFixed(v, proportion = 0.25, precision = 3) {
  if (!isNumber(v) || Number.isInteger(v) || /e/i.test(String(v))) return v;
  const decimals = (String(v).split(".")[1] || "").length;
  const toFixedL = Math.max(precision, Math.ceil(decimals * proportion));
  return Number.parseFloat(v.toFixed(Math.min(100, toFixedL)));
}

// ---- download file names ----
// The longest file name a download gets, in UTF-8 bytes: within every common
// file system's 255, with room for the browser's " (1)" on a repeat.
const MAX_FILE_NAME_BYTES = 150;
const utf8Bytes = (s) => new TextEncoder().encode(s).length;
// names Windows keeps for devices, with or without an extension
const RESERVED_NAME = /^(con|prn|aux|nul|com[0-9]|lpt[0-9])$/i;

// A file stem with nothing Windows, macOS or Linux refuses or mangles: a list
// ("a, b") reads "a - b", the characters / \ : * ? " < > | become "-",
// control characters become spaces, and no leading or trailing dots or spaces.
function safeStem(stem) {
  let s = String(stem)
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/\s*,\s*/g, " - ")
    .replace(/[\/:*?"<>|]+/g, "-")
    .replace(/\s+/g, " ");
  s = s.replace(/^[\s.\-]+|[\s.]+$/g, "");
  if (RESERVED_NAME.test(s)) s += "_";
  return s;
}

// The start and end of a stem around "...", within maxBytes; never splits a
// character.
function shorten(stem, maxBytes) {
  if (utf8Bytes(stem) <= maxBytes) return stem;
  const chars = Array.from(stem);
  const half = (maxBytes - 5) / 2; // around " ... "
  let head = "";
  let tail = "";
  for (const c of chars) {
    if (utf8Bytes(head + c) > half) break;
    head += c;
  }
  for (let i = chars.length - 1; i >= 0; i--) {
    if (utf8Bytes(chars[i] + tail) > half) break;
    tail = chars[i] + tail;
  }
  // cut between words when a word boundary is near
  const sp = head.lastIndexOf(" ");
  if (sp > head.length * 0.6) head = head.slice(0, sp);
  const st = tail.indexOf(" ");
  if (st >= 0 && st < tail.length * 0.4) tail = tail.slice(st + 1);
  return head.replace(/[\s.\-]+$/, "") + " ... " + tail.replace(/^[\s.\-]+/, "");
}

// safeFileName("NLCD Larimer, Jackson (30m).csv") -> "NLCD Larimer - Jackson (30m).csv":
// a download's file name made safe on Windows, macOS and Linux and kept
// readable; its extension (".csv", ".png", ...) is kept, a very long name
// keeps its start and end, and an empty one is named fallback.
export function safeFileName(name, fallback = "download") {
  const m = /^(.*?)(\.[A-Za-z0-9]{1,8})$/.exec(String(name));
  const ext = m ? m[2].toLowerCase() : "";
  let stem = safeStem(m ? m[1] : name);
  if (!stem) stem = fallback;
  return shorten(stem, MAX_FILE_NAME_BYTES - utf8Bytes(ext)) + ext;
}

// safeFileStem(stem): safeFileName without an extension.
export const safeFileStem = (stem, fallback = "download") => shorten(safeStem(stem) || fallback, MAX_FILE_NAME_BYTES - 8);
