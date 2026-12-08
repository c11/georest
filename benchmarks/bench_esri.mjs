// Request efficiency of geoView's ArcGIS client (src/georest/view/static/js/esri),
// against live services: an "old" copy of the client against this one, each
// run in a fresh node process (a cold page: no metadata or catalog cached),
// old and new interleaved. Every request is counted (fetch is wrapped) and
// timed; every answer is fingerprinted so old and new must chart the same.
//
//   node benchmarks/bench_esri.mjs --old C:/path/to/other/checkout/src [--runs 5]
//        [--only line,sankey,breaks,frames,page] [--chunks 5,10,20,41]
//
// --old is the other checkout's src folder (default: $GEOREST_OLD_SRC). With
// --chunks, the "line" chart runs once per CompositeBand chunk size (this
// code only) to choose COMPOSITE_YEARS in esri/charts.js.
//
// The services are found by search, never typed in: LCMS annual change on the
// IIPP portal (georest.esri.portal.searchPortal, a small Python step; set
// GEOREST_PYTHON to the interpreter, default "python"), and a feature layer
// drawn with class breaks from an ArcGIS Online search.
//
// Scenarios, each one cold page:
//   line    the LCMS timelapse's class areas over time (41 yearly images)
//   sankey  LCMS class transitions between 9 single-year periods
//   breaks  a class-breaks feature layer counted by its breaks
//   frames  the LCMS timelapse loader as the engine drives it (prepare, years,
//           every frame's URL), then the map's export images for frame 0, for
//           one 1280 x 800 view: time to first frame. Every frame's image URLs
//           are fingerprinted, so old and new must ask for the same images.
//   page    one page's catalog lookups: the timelapse loader (prepare, years,
//           frame URLs) and the Sankey period editor opened twice
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const NEW_SRC = path.resolve(HERE, "..", "src");
const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i > -1 ? args[i + 1] : dflt;
};

// ---- the area, view and periods ----
// a county-sized box on Colorado's Front Range, charted at zoom 11
const AREA = { type: "Polygon", coordinates: [[[-106.2, 40.25], [-105.0, 40.25], [-105.0, 41.0], [-106.2, 41.0], [-106.2, 40.25]]] };
const ZOOM = 11;
// Colorado, for the feature layer
const STATE_BOX = { type: "Polygon", coordinates: [[[-109.05, 37], [-102.05, 37], [-102.05, 41], [-109.05, 41], [-109.05, 37]]] };
const PERIODS = [1985, 1990, 1995, 2000, 2005, 2010, 2015, 2020, 2025].map((y) => [y, y]);
const VIEW = { lon: -105.6, lat: 40.6, zoom: 9, width: 1280, height: 800 };
const CTX = { units: "metric", showAs: "area", areaLabel: "Area", areaKey: "a", precision: null };

// ---- child: one scenario, one side, one cold process ----
async function child(side, scenario, src, services, chunk) {
  const mod = (p) => import(pathToFileURL(path.join(src, "georest/view/static/js", p)).href);
  const charts = await mod("esri/charts.js");
  const { esriFrameLoader } = await mod("esri/timelapse.js");
  const { serviceLegend } = await mod("esri/legend.js");
  const { chartParams } = await mod("engine/areachart.js");

  const stats = { requests: 0, failures: 0, s429: 0, byPath: {} };
  const realFetch = globalThis.fetch;
  const counted = async (url, init) => {
    stats.requests++;
    const key = String(url).replace(/\?.*$/, "").replace(/^.*\/(ImageServer|FeatureServer|MapServer)/, "$1");
    stats.byPath[key] = (stats.byPath[key] || 0) + 1;
    try {
      const r = await realFetch(url, init);
      if (!r.ok) stats.failures++;
      if (r.status === 429) stats.s429++;
      return r;
    } catch (e) {
      stats.failures++;
      throw e;
    }
  };
  const hash = (v) => createHash("sha256").update(typeof v === "string" || Buffer.isBuffer(v) ? v : JSON.stringify(v)).digest("hex").slice(0, 16);

  // the layer's legend, as the page has it before a chart: asked outside the
  // client's caches and not counted
  const lcms = services.lcms;
  const plain = async (u) => (await realFetch(u)).json();
  const info = await plain(`${lcms}?f=json`);
  const legend = await serviceLegend(lcms, info, {}, { fetch: realFetch, title: "LCMS" });
  const layer = { id: "lcms", name: "LCMS", kind: "esri.timelapse", item: lcms, legend, viz: { timelapse: true } };
  const cctx = (kind, extra = {}) => ({ fetch: counted, zoom: ZOOM, kind, params: chartParams(layer), ...(chunk ? { compositeYears: chunk } : {}), ...extra });

  const out = { side, scenario };
  const t0 = performance.now();
  try {
    if (scenario === "line") {
      const e = await charts.imageChart(layer, { geojson: AREA }, cctx("line"));
      const d = e.results(CTX)[0].data;
      out.fingerprint = hash({ columns: d.columns, rows: d.rows });
    } else if (scenario === "sankey") {
      const e = await charts.imageChart(layer, { geojson: AREA }, cctx("sankey", { periods: PERIODS }));
      const d = e.results(CTX)[0].data;
      out.fingerprint = hash({ links: d.links, matrix: d.matrix });
    } else if (scenario === "breaks") {
      const fl = { id: "f", name: "Breaks", kind: "esri.feature", item: services.breaks, viz: {} };
      const e = await charts.featureChart(fl, { geojson: STATE_BOX }, { fetch: counted, kind: "line", params: chartParams(fl) });
      const d = e.results(CTX)[0].data;
      out.fingerprint = hash({ columns: d.columns, rows: d.rows });
    } else if (scenario === "frames") {
      const { frameUrls, images } = await frames(esriFrameLoader, counted, layer, realFetch, t0, out);
      out.fingerprint = hash({ frameUrls, images });
    } else if (scenario === "page") {
      const ld = esriFrameLoader({ fetch: counted, swatchColors: async (lg) => lg }, layer);
      await ld.prepare();
      const years = await ld.years();
      await Promise.all(years.map((_, i) => ld.frame(i)));
      const editorYears = [await charts.serviceYears(layer, { fetch: counted }), await charts.serviceYears(layer, { fetch: counted })];
      out.fingerprint = hash({ years, editorYears });
    }
  } catch (e) {
    out.error = String((e && e.message) || e);
  }
  out.ms = Math.round(performance.now() - t0);
  Object.assign(out, stats);
  return out;
}

// The engine's sequence for a timelapse (engine/timelapse.js load): prepare,
// years, every frame's URL; then the map asks for frame 0's images for one
// view (each block image once, as engine/tiles.js does).
async function frames(esriFrameLoader, counted, layer, realFetch, t0, out) {
  const ld = esriFrameLoader({ fetch: counted, swatchColors: async (lg) => lg }, layer);
  await ld.prepare();
  const years = await ld.years();
  const fns = await Promise.all(years.map((_, i) => ld.frame(i)));
  out.urlsMs = Math.round(performance.now() - t0);
  const tiles = viewTiles(VIEW);
  const frameUrls = fns.map((fn) => [...new Set(tiles.map(([x, y]) => {
    const u = fn({ x, y }, VIEW.zoom);
    return typeof u === "string" ? u : u.url;
  }))]);
  const images = [];
  const load = async (k) => {
    const got = await Promise.all(frameUrls[k].map(async (u) => {
      const r = await counted(u);
      const b = Buffer.from(await r.arrayBuffer());
      return createHash("sha256").update(b).digest("hex").slice(0, 16);
    }));
    images[k] = got;
  };
  await load(0);
  out.ttffMs = Math.round(performance.now() - t0);
  out.imagesPerFrame = frameUrls[0].length;
  return { frameUrls, images };
}

// The map tiles a view covers: [[x, y]] at its zoom.
function viewTiles({ lon, lat, zoom, width, height }) {
  const n = 2 ** zoom;
  const px = ((lon + 180) / 360) * n * 256;
  const s = Math.sin((lat * Math.PI) / 180);
  const py = (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n * 256;
  const out = [];
  for (let x = Math.floor((px - width / 2) / 256); x <= Math.floor((px + width / 2) / 256); x++)
    for (let y = Math.floor((py - height / 2) / 256); y <= Math.floor((py + height / 2) / 256); y++) out.push([x, y]);
  return out;
}

// ---- parent: find the services, run every scenario interleaved, report ----
function findLcms() {
  const py = process.env.GEOREST_PYTHON || "python";
  const code = [
    "from georest.esri import portal",
    `print(next(h["url"] for h in portal.searchPortal('LCMS annual change type:"Image Service"', portal="iipp", limit=100) if "AnnualChange" in h["title"] and h["title"].endswith("_CONUS")))`,
  ].join("\n");
  const r = spawnSync(py, ["-c", code], { encoding: "utf8", env: { ...process.env, PYTHONPATH: NEW_SRC } });
  if (r.status !== 0) throw new Error("the LCMS search failed: " + r.stderr);
  return r.stdout.trim();
}

async function findBreaksLayer() {
  const q = 'county unemployment rate type:"Feature Service"';
  const s = await (await fetch("https://www.arcgis.com/sharing/rest/search?" + new URLSearchParams({ q, num: "40", f: "json", sortField: "numviews", sortOrder: "desc" }))).json();
  for (const it of s.results || []) {
    if (!it.url) continue;
    const u = it.url.replace(/\/+$/, "") + (/\/\d+$/.test(it.url) ? "" : "/0");
    try {
      const i = await (await fetch(u + "?f=json")).json();
      const r = (i.drawingInfo && i.drawingInfo.renderer) || {};
      if (r.type === "classBreaks" && (r.classBreakInfos || []).length >= 5 && (i.advancedQueryCapabilities || {}).supportsSqlExpression) return { url: u, title: it.title, breaks: r.classBreakInfos.length };
    } catch (e) {
      // the next result
    }
  }
  throw new Error("no class-breaks feature layer found for: " + q);
}

const median = (xs) => {
  const s = xs.slice().sort((a, b) => a - b);
  return s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2;
};

async function main() {
  if (args[0] === "--child") {
    const [, side, scenario, src, servicesJson, chunk] = args;
    const r = await child(side, scenario, src, JSON.parse(servicesJson), chunk ? Number(chunk) : null);
    process.stdout.write("RESULT " + JSON.stringify(r) + "\n");
    return;
  }
  const oldSrc = opt("old", process.env.GEOREST_OLD_SRC);
  if (!oldSrc) throw new Error("--old <the other checkout's src folder> (or GEOREST_OLD_SRC) is required");
  const runs = Number(opt("runs", 5));
  const only = opt("only", "line,sankey,breaks,frames,page").split(",");
  const chunks = opt("chunks", null);

  const lcms = findLcms();
  const breaks = only.includes("breaks") ? await findBreaksLayer() : null;
  console.log(`LCMS: ${lcms}`);
  if (breaks) console.log(`class breaks: ${breaks.title} (${breaks.breaks} breaks): ${breaks.url}`);
  const services = JSON.stringify({ lcms, breaks: breaks && breaks.url });

  // the variants: old and new, or old and new at each chunk size
  const variants = chunks
    ? chunks.split(",").map((c) => ({ name: `new@${c}`, src: NEW_SRC, chunk: c }))
    : [{ name: "old", src: oldSrc }, { name: "new", src: NEW_SRC }];
  const scenarios = chunks ? ["line"] : only;
  const results = [];
  for (let r = 0; r < runs; r++) {
    for (const sc of scenarios) {
      // interleaved, the order turned each run
      const order = variants.map((_, i) => variants[(i + r) % variants.length]);
      for (const v of order) {
        const p = spawnSync(process.execPath, [fileURLToPath(import.meta.url), "--child", v.name, sc, v.src, services, v.chunk || ""], { encoding: "utf8", maxBuffer: 1 << 26 });
        const line = (p.stdout || "").split("\n").find((l) => l.startsWith("RESULT "));
        const res = line ? JSON.parse(line.slice(7)) : { side: v.name, scenario: sc, error: (p.stderr || "no result").trim() };
        res.side = v.name;
        results.push(res);
        console.log(`run ${r + 1} ${sc.padEnd(6)} ${v.name.padEnd(7)} ${String(res.ms).padStart(6)} ms  ${String(res.requests).padStart(3)} requests  ${res.failures || 0} failed  ${res.s429 || 0} x 429${res.ttffMs !== undefined ? `  first frame ${res.ttffMs} ms` : ""}${res.error ? "  ERROR " + res.error : ""}  ${res.fingerprint || ""}`);
      }
    }
  }

  console.log("\nscenario variant   ms median (min-max)       requests  failed  429  results");
  for (const sc of scenarios) {
    const prints = new Set(results.filter((x) => x.scenario === sc && x.fingerprint).map((x) => x.fingerprint));
    for (const v of variants) {
      const rs = results.filter((x) => x.scenario === sc && x.side === v.name);
      const ok = rs.filter((x) => !x.error);
      const ms = ok.map((x) => x.ms);
      const reqs = ok.map((x) => x.requests);
      const extra = sc === "frames" && ok.length ? `  first frame ${median(ok.map((x) => x.ttffMs))} (${Math.min(...ok.map((x) => x.ttffMs))}-${Math.max(...ok.map((x) => x.ttffMs))}) ms, frame urls ${median(ok.map((x) => x.urlsMs))} ms, ${ok[0].imagesPerFrame} images/frame` : "";
      console.log(
        `${sc.padEnd(8)} ${v.name.padEnd(8)} ${ok.length ? `${median(ms)} (${Math.min(...ms)}-${Math.max(...ms)})` : "-"}`.padEnd(46) +
          `${ok.length ? median(reqs) : "-"}`.padStart(8) +
          `${rs.reduce((s, x) => s + (x.failures || 0), 0) + rs.filter((x) => x.error).length}`.padStart(8) +
          `${rs.reduce((s, x) => s + (x.s429 || 0), 0)}`.padStart(5) +
          `  ${rs.filter((x) => x.error).length ? rs.filter((x) => x.error).length + " errors" : ""}${extra}`
      );
    }
    console.log(`${"".padEnd(8)} ${prints.size === 1 ? "identical results across every run" : `${prints.size} different results: ${[...prints].join(", ")}`}`);
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
