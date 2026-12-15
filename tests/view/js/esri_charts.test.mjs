// Chart area on ArcGIS services (js/esri/charts.js): class areas from an
// image service's computeHistograms, class transitions for a Sankey, and
// feature counts from outStatistics, on recorded answers.
import { test } from "node:test";
import assert from "node:assert/strict";
import { fakeFetch, fixture, response } from "./esrifake.mjs";
import { imageChart, featureChart, histogramCounts, COMPOSITE_YEARS } from "../../../src/georest/view/static/js/esri/charts.js";
import { chartParams } from "../../../src/georest/view/static/js/engine/areachart.js";

const LCMS = fixture("lcms_info").request.url;
const MTBS63 = fixture("mtbs63_info").request.url;
const SQUARE = { type: "Polygon", coordinates: [[[-105.7, 40.55], [-105.6, 40.55], [-105.6, 40.65], [-105.7, 40.65], [-105.7, 40.55]]] };
const COLORS = ["#3d4551", "#f39268", "#d54309", "#00a398", "#1b1716", "#ff0000", "#00ff00", "#0000ff", "#ff00ff", "#00ffff", "#ffff00", "#888888", "#123456", "#654321", "#abcdef", "#fedcba"];
const LEGEND = {
  type: "images",
  items: response("lcms_legend").layers[0].legend.map((it, i) => ({ label: it.label, src: "data:image/png;base64,", value: i + 1, color: COLORS[i] })),
};
const CTX = { units: "metric", showAs: "area", areaLabel: "Square", areaKey: "k", precision: null };

test("histogramCounts: one count per value, empty bins dropped", () => {
  const h = response("lcms_histograms_2021").histograms[0];
  const c = histogramCounts(h, true);
  assert.equal(c["15"], h.counts[15]);
  assert.equal(c["0"], undefined);
  assert.equal(Object.keys(c).length, h.counts.filter(Boolean).length);
});

test("class areas from computeHistograms, named and colored by the legend", async () => {
  const fetch = fakeFetch([[LCMS, "lcms_info"], [LCMS + "/computeHistograms", "lcms_histograms_2021"]]);
  const layer = { id: "l", name: "LCMS 2021", kind: "esri.image", item: LCMS, legend: LEGEND, viz: { esri: { time: [1609459200000, 1640995199999] } } };
  const entry = await imageChart(layer, { geojson: SQUARE }, { fetch, zoom: 12, kind: "line", params: chartParams(layer) });
  const p = fetch.calls.find((c) => c.base.endsWith("/computeHistograms")).params;
  assert.equal(p.time, "1609459200000,1640995199999");
  assert.equal(p.geometryType, "esriGeometryPolygon");
  const px = JSON.parse(p.pixelSize);
  assert.equal(px.x, 38.21851414258813, "one map pixel at zoom 12, in Web Mercator meters (above the service's 30)");
  const [r] = entry.results(CTX);
  assert.equal(r.kind, "chart");
  const h = response("lcms_histograms_2021").histograms[0];
  const names = r.data.columns;
  assert.ok(names.includes("Stable") && names.includes("Vegetation Growth") && !names.includes("0"), names.join(","));
  assert.equal(r.data.colors[names.indexOf("Stable")], COLORS[14]);
  // hectares: counts times the ground pixel area
  const ground = px.x * Math.cos(((40.55 + 40.65) / 2) * (Math.PI / 180));
  const stable = r.data.rows[0].values[names.indexOf("Stable")];
  assert.ok(Math.abs(stable - (h.counts[15] * ground * ground) / 10000) <= 1, `${stable}`);
});

test("a long area goes as a POST", async () => {
  const fetch = fakeFetch([[LCMS, "lcms_info"], [LCMS + "/computeHistograms", "lcms_histograms_2021"]]);
  const ring = Array.from({ length: 300 }, (_, i) => [-105.7 + 0.1 * Math.cos((i / 300) * 2 * Math.PI), 40.6 + 0.05 * Math.sin((i / 300) * 2 * Math.PI)]);
  ring.push(ring[0]);
  const layer = { id: "l", name: "L", kind: "esri.image", item: LCMS, legend: LEGEND, viz: {} };
  await imageChart(layer, { geojson: { type: "Polygon", coordinates: [ring] } }, { fetch, zoom: 12, kind: "line", params: chartParams(layer) });
  assert.equal(fetch.calls.find((c) => c.base.endsWith("/computeHistograms")).method, "POST");
});

test("a range of years is refused for an image service Sankey, by name", async () => {
  const fetch = fakeFetch([[LCMS, "lcms_info"]]);
  const layer = { id: "l", name: "LCMS", kind: "esri.timelapse", item: LCMS, legend: LEGEND, viz: { timelapse: true, areaChartParams: { sankey: true } } };
  await assert.rejects(
    imageChart(layer, { geojson: SQUARE }, { fetch, zoom: 12, kind: "sankey", params: chartParams(layer), periods: [[1990, 1992], [1998, 1998]] }),
    /LCMS.*single years.*1990-1992/
  );
  assert.equal(fetch.calls.filter((c) => c.base.endsWith("/computeHistograms")).length, 0);
});

test("class transitions between two periods, for a Sankey", async () => {
  const fetch = fakeFetch([
    [LCMS, "lcms_info"],
    [(r) => r.base === LCMS + "/query" && /1990/.test(r.params.where || ""), "lcms_catalog_1990"],
    [(r) => r.base === LCMS + "/query" && /1998/.test(r.params.where || ""), "lcms_catalog_1998"],
    [LCMS + "/computeHistograms", "lcms_transition_1990_1998"],
  ]);
  const layer = { id: "l", name: "LCMS", kind: "esri.timelapse", item: LCMS, legend: LEGEND, viz: { timelapse: true, areaChartParams: { sankey: true } } };
  const entry = await imageChart(layer, { geojson: SQUARE }, { fetch, zoom: 12, kind: "sankey", params: chartParams(layer), periods: [[1990, 1990], [1998, 1998]] });
  const rr = JSON.parse(fetch.calls.find((c) => c.base.endsWith("/computeHistograms")).params.renderingRule);
  assert.equal(rr.rasterFunctionArguments.Raster2, "$54");
  assert.equal(rr.rasterFunctionArguments.Raster.rasterFunctionArguments.Raster, "$46");
  assert.equal(rr.rasterFunctionArguments.Raster.rasterFunctionArguments.Raster2, 17);
  const [s] = entry.results(CTX);
  assert.equal(s.kind, "sankey");
  // every link is a from class and a to class decoded from v = from * 17 + to
  const h = response("lcms_transition_1990_1998").histograms[0];
  let biggest = 0;
  h.counts.forEach((n, i) => n > h.counts[biggest] && (biggest = i));
  const v = Math.round(h.min + 0.5 + biggest);
  const from = LEGEND.items[Math.floor(v / 17) - 1].label;
  const to = LEGEND.items[(v % 17) - 1].label;
  assert.ok(s.data.links.some((l) => l.source_name === `1990 ${from}` && l.target_name === `1998 ${to}`), JSON.stringify(s.data.links.slice(0, 3)));
  // and the direction: the biggest change between two different classes
  let change = -1;
  h.counts.forEach((c, i) => {
    const val = Math.round(h.min + 0.5 + i);
    const f = Math.floor(val / 17);
    const t = val % 17;
    const back = Math.round(t * 17 + f - h.min - 0.5);
    if (f !== t && c > 0 && c !== (h.counts[back] || 0) && (change < 0 || c > h.counts[change])) change = i;
  });
  const cv = Math.round(h.min + 0.5 + change);
  const m = s.data.matrix["1990 → 1998"];
  const fi = Math.floor(cv / 17) - 1;
  const ti = (cv % 17) - 1;
  const back = m.values[ti][m.columns.indexOf(LEGEND.items[fi].label)];
  const fwd = m.values[fi][m.columns.indexOf(LEGEND.items[ti].label)];
  assert.ok(fwd > back, `${LEGEND.items[fi].label} to ${LEGEND.items[ti].label}: ${fwd} vs back ${back}`);
});

test("features counted by a field within the area, colored as drawn", async () => {
  const fetch = fakeFetch([[MTBS63, "mtbs63_info"], [MTBS63 + "/query", "mtbs63_outstatistics"]]);
  const layer = { id: "f", name: "Fires", kind: "esri.feature", item: MTBS63, viz: { chartField: "fire_type", esri: { where: "year >= 2018" } } };
  const entry = await featureChart(layer, { geojson: SQUARE }, { fetch, kind: "line", params: chartParams(layer) });
  const p = fetch.calls.find((c) => c.base === MTBS63 + "/query").params;
  assert.equal(p.groupByFieldsForStatistics, "fire_type");
  assert.deepEqual(JSON.parse(p.outStatistics)[0].statisticType, "count");
  assert.equal(p.where, "year >= 2018");
  const [r] = entry.results(CTX);
  const groups = response("mtbs63_outstatistics").features.map((f) => f.attributes.fire_type);
  assert.deepEqual(r.data.columns.slice().sort(), groups.slice().sort());
  const want = response("mtbs63_outstatistics").features.find((f) => f.attributes.fire_type === r.data.columns[0]).attributes.v;
  assert.equal(r.data.rows[0].values[0], want);
  assert.equal(r.data.yLabel, "Features");
  // Show as %: a percent of the features
  const [pct] = entry.results({ ...CTX, showAs: "pct" });
  const sum = r.data.rows[0].values.reduce((x, y) => x + y, 0);
  assert.ok(Math.abs(pct.data.rows[0].values.reduce((x, y) => x + y, 0) - 100) < 1e-9);
  assert.ok(Math.abs(pct.data.rows[0].values[0] - (100 * want) / sum) < 1e-9);
  assert.equal(pct.data.yLabel, "% of features");
});

test("a timelapse's histograms go a few at a time, and a refused one is asked again", async () => {
  let inFlight = 0;
  let most = 0;
  let refused = false;
  const fetch = fakeFetch([
    [LCMS, "lcms_info"],
    [LCMS + "/query", "lcms_catalog_years"],
    [
      LCMS + "/computeHistograms",
      () => {
        if (!refused) {
          refused = true;
          return new TypeError("Failed to fetch");
        }
        return response("lcms_histograms_2021");
      },
    ],
  ]);
  const slow = async (url, init) => {
    inFlight++;
    most = Math.max(most, inFlight);
    await new Promise((r) => setTimeout(r, 2));
    try {
      return await fetch(url, init);
    } finally {
      inFlight--;
    }
  };
  slow.calls = fetch.calls;
  const layer = { id: "l", name: "LCMS", kind: "esri.timelapse", item: LCMS, legend: LEGEND, viz: { timelapse: true } };
  const entry = await imageChart(layer, { geojson: SQUARE }, { fetch: slow, zoom: 12, kind: "line", params: chartParams(layer), retryDelay: 1 });
  const [r] = entry.results(CTX);
  const years = response("lcms_catalog_years").features.length;
  assert.equal(r.data.rows.length, years);
  assert.ok(most <= 5, `at most 4 histograms (plus metadata) at once, saw ${most}`);
  assert.equal(fetch.calls.filter((c) => c.base.endsWith("/computeHistograms")).length, years + 1);
});

test("charting before the layer's legend has arrived still names the classes", async () => {
  const { esriPlugin } = await import("../../../src/georest/view/static/js/plugins/esri.js");
  const fetch = fakeFetch([[LCMS, "lcms_info"], [LCMS + "/legend", "lcms_legend"], [LCMS + "/computeHistograms", "lcms_histograms_2021"]]);
  const layer = { id: "l", name: "LCMS 2021", kind: "esri.image", item: LCMS, legend: null, viz: { esri: { time: [1609459200000, 1640995199999] } } };
  const entry = await esriPlugin.chart(layer, { geojson: SQUARE }, { fetch, zoom: 12, kind: "line", params: chartParams(layer) });
  const [r] = entry.results(CTX);
  assert.ok(r.data.columns.includes("Stable"), r.data.columns.join(","));
});

// ---- request efficiency: a synthetic yearly image service at its own URL ----
// 41 catalog images, one per year 1985-2025 (object id 100 + year index),
// each with its own histogram, so a histogram in the wrong year shows.
const YEARS41 = Array.from({ length: 41 }, (_, i) => 1985 + i);
const oidOf = (y) => 100 + (y - 1985);
const histOf = (oid) => ({ size: 17, min: -0.5, max: 16.5, counts: Array.from({ length: 17 }, (_, c) => (c ? (oid * 7 + c * 3) % 11 : 0)) });
function yearlyService(name, { composite = true, catalog = null, cutShort = false, oneBand = false } = {}) {
  const url = `https://example.com/arcgis/rest/services/${name}/ImageServer`;
  const info = {
    timeInfo: { startTimeField: "start_time", endTimeField: "end_time", timeExtent: [Date.UTC(1985, 0, 1), Date.UTC(2025, 11, 31)] },
    fields: [{ name: "objectid", type: "esriFieldTypeOID" }, { name: "year", type: "esriFieldTypeSmallInteger" }],
    objectIdField: "objectid",
    maxValues: [16],
    pixelSizeX: 30,
    pixelType: "U8",
    spatialReference: { wkid: 102100, latestWkid: 3857 },
  };
  const items = catalog || YEARS41.map((y) => ({ objectid: oidOf(y), year: y }));
  let inFlight = 0;
  const seen = { most: 0 };
  const fake = fakeFetch([
    [url, info],
    [(r) => r.base === url + "/query" && r.params.returnDistinctValues === "true", { features: [...new Set(items.map((i) => i.year))].map((year) => ({ attributes: { year } })) }],
    [(r) => r.base === url + "/query", (r) => {
      const m = /year = (\d+)/.exec(r.params.where || "");
      const rows = m ? items.filter((i) => i.year === Number(m[1])) : items;
      if (cutShort && !m) return { objectIdFieldName: "objectid", exceededTransferLimit: true, features: rows.slice(0, 3).map((attributes) => ({ attributes })) };
      return { objectIdFieldName: "objectid", features: rows.map((attributes) => ({ attributes })) };
    }],
    [url + "/computeHistograms", (r) => {
      const rule = r.params.renderingRule ? JSON.parse(r.params.renderingRule) : null;
      if (rule && rule.rasterFunction === "CompositeBand") {
        if (!composite) return { error: { code: 400, message: "Unable to complete operation.", details: [] } };
        const hs = rule.rasterFunctionArguments.Rasters.map((s) => histOf(Number(String(s).slice(1))));
        return { histograms: oneBand ? hs.slice(0, 1) : hs };
      }
      if (rule && rule.rasterFunction === "Arithmetic") {
        const a = Number(rule.rasterFunctionArguments.Raster.rasterFunctionArguments.Raster.slice(1));
        const b = Number(rule.rasterFunctionArguments.Raster2.slice(1));
        const v = ((a % 16) + 1) * 17 + (b % 16) + 1;
        return { histograms: [{ size: 1, min: v - 0.5, max: v + 0.5, counts: [a + b] }] };
      }
      const t = Number(String(r.params.time).split(",")[0]);
      const y = new Date(t).getUTCFullYear();
      const it = items.find((i) => i.year === y);
      return { histograms: [histOf(it ? it.objectid : 0)] };
    }],
  ]);
  const fetch = async (u, init) => {
    inFlight++;
    seen.most = Math.max(seen.most, inFlight);
    await new Promise((r) => setTimeout(r, 2));
    try {
      return await fake(u, init);
    } finally {
      inFlight--;
    }
  };
  fetch.calls = fake.calls;
  return { url, fetch, seen, layer: { id: name, name, kind: "esri.timelapse", item: url, legend: LEGEND, viz: { timelapse: true } } };
}
const histCalls = (fetch) => fetch.calls.filter((c) => c.base.endsWith("/computeHistograms"));
// the chart's rows, as a value per class per year
const rowsOf = (entry) => entry.results(CTX)[0].data.rows.map((r) => [r.label, r.values]);
const expectedRows = async (name) => {
  const s = yearlyService(name, { composite: false });
  return rowsOf(await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "line", params: chartParams(s.layer), retryDelay: 1 }));
};

test("a timelapse's yearly histograms come several years per request (CompositeBand of catalog images), a few requests at a time", async () => {
  const s = yearlyService("composite");
  const entry = await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "line", params: chartParams(s.layer) });
  const calls = histCalls(s.fetch);
  assert.equal(calls.length, Math.ceil(41 / COMPOSITE_YEARS), `${calls.length} histogram requests for 41 years`);
  const rasters = calls.map((c) => JSON.parse(c.params.renderingRule)).map((r) => (assert.equal(r.rasterFunction, "CompositeBand"), r.rasterFunctionArguments.Rasters));
  assert.deepEqual(rasters.flat(), YEARS41.map((y) => `$${oidOf(y)}`), "every year's image once, in year order");
  assert.ok(calls.every((c) => c.params.time === undefined));
  assert.ok(s.seen.most <= 4, `at most 4 requests at once, saw ${s.seen.most}`);
  // the years and their images from one catalog query
  assert.equal(s.fetch.calls.filter((c) => c.base.endsWith("/query")).length, 1);
  assert.deepEqual(rowsOf(entry), await expectedRows("composite-check"), "the same chart as one histogram per year");
});

test("a service that refuses CompositeBand is asked one year at a time, with the same chart", async () => {
  const s = yearlyService("nocomposite", { composite: false });
  const entry = await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "line", params: chartParams(s.layer), retryDelay: 1 });
  const perYear = histCalls(s.fetch).filter((c) => c.params.time !== undefined);
  assert.equal(perYear.length, 41);
  assert.equal(rowsOf(entry).length, 41);
  assert.ok(s.seen.most <= 5, `a few at a time, saw ${s.seen.most}`);
});

test("a service that answers CompositeBand with one histogram, not one per year, is asked a year at a time", async () => {
  const s = yearlyService("oneband", { oneBand: true });
  const entry = await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "line", params: chartParams(s.layer) });
  assert.deepEqual(rowsOf(entry), await expectedRows("oneband-check"));
});

test("a catalog year with two images, or a layer drawn with its own rule, is charted one year at a time", async () => {
  const two = YEARS41.map((y) => ({ objectid: oidOf(y), year: y })).concat([{ objectid: 999, year: 1990 }]);
  const s = yearlyService("twoimages", { catalog: two });
  await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "line", params: chartParams(s.layer) });
  assert.ok(histCalls(s.fetch).every((c) => c.params.time !== undefined && !c.params.renderingRule));
  const r = yearlyService("ownrule");
  r.layer.viz.esri = { renderingRule: { rasterFunction: "Remap" } };
  await imageChart(r.layer, { geojson: SQUARE }, { fetch: r.fetch, zoom: 12, kind: "line", params: chartParams(r.layer) });
  const calls = histCalls(r.fetch);
  assert.equal(calls.length, 41);
  assert.ok(calls.every((c) => JSON.parse(c.params.renderingRule).rasterFunction === "Remap" && c.params.time !== undefined));
});

test("a Sankey looks the catalog up once and asks for its period pairs together", async () => {
  const periods = [1985, 1990, 1995, 2000, 2005, 2010, 2015, 2020, 2025].map((y) => [y, y]);
  const s = yearlyService("sankeyfast");
  const entry = await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "sankey", params: chartParams(s.layer), periods });
  const queries = s.fetch.calls.filter((c) => c.base.endsWith("/query"));
  assert.equal(queries.length, 1, queries.map((q) => q.params.where).join(" | "));
  const calls = histCalls(s.fetch);
  assert.equal(calls.length, periods.length - 1);
  const pairs = calls.map((c) => JSON.parse(c.params.renderingRule)).map((r) => [r.rasterFunctionArguments.Raster.rasterFunctionArguments.Raster, r.rasterFunctionArguments.Raster2]);
  assert.deepEqual(pairs.sort(), periods.slice(0, -1).map((p, i) => [`$${oidOf(p[0])}`, `$${oidOf(periods[i + 1][0])}`]).sort());
  assert.ok(s.seen.most > 1 && s.seen.most <= 4, `pairs asked together, a few at a time: ${s.seen.most} at once`);
  const [r] = entry.results(CTX);
  assert.equal(r.kind, "sankey");
  // the same Sankey as a catalog cut short at its record limit, asked year by year
  const slow = yearlyService("sankeyslow", { cutShort: true });
  const want = await imageChart(slow.layer, { geojson: SQUARE }, { fetch: slow.fetch, zoom: 12, kind: "sankey", params: chartParams(slow.layer), periods });
  assert.ok(r.data.links.length > 0);
  assert.deepEqual({ ...r.data, layerName: null }, { ...want.results(CTX)[0].data, layerName: null });
});

test("a Sankey period with no catalog image is named", async () => {
  const s = yearlyService("sankeygap", { catalog: YEARS41.filter((y) => y !== 1995).map((y) => ({ objectid: oidOf(y), year: y })) });
  await assert.rejects(
    imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "sankey", params: chartParams(s.layer), periods: [[1990, 1990], [1995, 1995], [2000, 2000]] }),
    /sankeygap has no image for 1995\./
  );
});

test("a catalog cut short at the service's record limit is looked up year by year, as before", async () => {
  const s = yearlyService("cutshort", { cutShort: true });
  const periods = [[1985, 1985], [2000, 2000], [2020, 2020]];
  await imageChart(s.layer, { geojson: SQUARE }, { fetch: s.fetch, zoom: 12, kind: "sankey", params: chartParams(s.layer), periods });
  const wheres = s.fetch.calls.filter((c) => c.base.endsWith("/query")).map((c) => c.params.where);
  assert.deepEqual(wheres.filter((w) => w !== "1=1").sort(), ["year = 2000", "year = 2020"], "1985 came with the first page");
});

// ---- a feature layer drawn with class breaks ----
const FEATURE_VALUES = [-5, 0, 0.5, 1, 2, 2.5, 3, 3, 10, 50, 99, 100, 150, null];
function breaksLayer(name, { sqlExpressions = true, refuseExpressions = false } = {}) {
  const url = `https://example.com/arcgis/rest/services/${name}/FeatureServer/0`;
  const info = {
    type: "Feature Layer",
    objectIdField: "OBJECTID",
    advancedQueryCapabilities: { supportsStatistics: true, supportsSqlExpression: sqlExpressions },
    drawingInfo: {
      renderer: {
        type: "classBreaks",
        field: "pop",
        minValue: 0,
        classBreakInfos: [100, 1, 3, 2, 10].map((m) => ({ classMaxValue: m, label: `to ${m}`, symbol: { type: "esriSFS", color: [m, 0, 0, 255] } })),
      },
    },
  };
  // pop > 2 AND pop <= 3, as the queries say it
  const test1 = (cond, v) => {
    const m = /^pop (>=|>) (\S+) AND pop <= (\S+)$/.exec(cond.trim());
    if (!m) throw new Error("unexpected condition " + cond);
    const lo = Number(m[2]);
    return v !== null && (m[1] === ">=" ? v >= lo : v > lo) && v <= Number(m[3]);
  };
  const of = (cond, then) => FEATURE_VALUES.reduce((s, v) => s + (test1(cond, v) ? (then === "1" ? 1 : v) : 0), 0);
  let inFlight = 0;
  const seen = { most: 0 };
  const fake = fakeFetch([
    [url, info],
    [url + "/query", (r) => {
      const stats = JSON.parse(r.params.outStatistics);
      if (stats.some((s) => /CASE/.test(s.onStatisticField))) {
        if (refuseExpressions) return { error: { code: 400, message: "Unable to perform query.", details: [] } };
        const attributes = {};
        stats.forEach((s) => {
          const m = /^CASE WHEN (.*) THEN (\S+) ELSE 0 END$/.exec(s.onStatisticField);
          attributes[s.outStatisticFieldName] = of(m[1], m[2]);
        });
        return { features: [{ attributes }] };
      }
      const cond = /^\(1=1\) AND (.*)$/.exec(r.params.where)[1];
      return { features: [{ attributes: { v: of(cond, stats[0].statisticType === "count" ? "1" : "pop") } }] };
    }],
  ]);
  const fetch = async (u, init) => {
    inFlight++;
    seen.most = Math.max(seen.most, inFlight);
    await new Promise((r) => setTimeout(r, 2));
    try {
      return await fake(u, init);
    } finally {
      inFlight--;
    }
  };
  fetch.calls = fake.calls;
  return { fetch, seen, layer: { id: name, name, kind: "esri.feature", item: url, viz: {} } };
}
const barOf = async (b) => (await featureChart(b.layer, { geojson: SQUARE }, { fetch: b.fetch, kind: "line", params: chartParams(b.layer) })).results(CTX)[0].data;
const queryCalls = (b) => b.fetch.calls.filter((c) => c.base.endsWith("/query"));

test("class breaks are counted in one request where the layer takes SQL expressions", async () => {
  const one = breaksLayer("breaksone");
  const got = await barOf(one);
  assert.equal(queryCalls(one).length, 1);
  const each = breaksLayer("breakseach", { sqlExpressions: false });
  const want = await barOf(each);
  assert.equal(queryCalls(each).length, 5);
  assert.deepEqual(got.rows, want.rows);
  assert.deepEqual(got.columns, want.columns);
  // 0, 0.5, 1 | 2 | 2.5, 3, 3 | 10 | 50, 99, 100
  assert.deepEqual(got.rows[0].values, [3, 1, 3, 1, 3]);
});

test("class breaks without SQL expressions go a few requests at a time", async () => {
  const b = breaksLayer("breakscap", { sqlExpressions: false });
  await barOf(b);
  assert.ok(b.seen.most <= 4, `at most 4 at once, saw ${b.seen.most}`);
});

test("a layer that refuses the expressions is counted a break at a time, with the same chart", async () => {
  const b = breaksLayer("breaksrefused", { refuseExpressions: true });
  const got = await barOf(b);
  assert.equal(queryCalls(b).length, 6);
  assert.deepEqual(got.rows[0].values, [3, 1, 3, 1, 3]);
});

test("class breaks summed by a value field in one request", async () => {
  const one = breaksLayer("breakssum");
  one.layer.viz = { chartStatistic: "sum", chartValueField: "pop" };
  const each = breaksLayer("breakssumeach", { sqlExpressions: false });
  each.layer.viz = { chartStatistic: "sum", chartValueField: "pop" };
  const [got, want] = [await barOf(one), await barOf(each)];
  assert.equal(queryCalls(one).length, 1);
  assert.deepEqual(got.rows, want.rows);
  assert.deepEqual(got.rows[0].values, [1.5, 2, 8.5, 10, 249]);
});
