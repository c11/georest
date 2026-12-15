// The pure halves of the chart renderers: the Plotly figure for a chart
// result (port of area-charting.js makeChart) and the d3-sankey graph for a
// Sankey result (port of charts.py D3_SANKEY_TEMPLATE, outer-column labels).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chartParams, lineResult, sankeyResult } from "../../../src/georest/view/static/js/engine/areachart.js";
import { chartFigure, barData, quantile, pngTitle, pngLegend } from "../../../src/georest/view/static/js/charts/plotly.js";
import { sankeyGraph, nodeLabelShown, linkTip, sankeyTitle, wrapText, sankeySizes, SANKEY_PNG_WIDTH } from "../../../src/georest/view/static/js/charts/sankey.js";

const FIX = join(dirname(fileURLToPath(import.meta.url)), "fixtures", "charts");
const load = (n) => JSON.parse(readFileSync(join(FIX, n), "utf-8"));
const LCMS = load("lcms_land_cover.json");
const NLCD = load("nlcd_2021.json");
const SANKEY = load("lcms_sankey.json");
const THEME = { ink: "#111", mute: "#666", faint: "#999", line: "#ddd", solid: "#fff", font: "Barlow", series: ["#00897b", "#e2602a"] };
const CTX = { units: "metric", showAs: "pct", areaLabel: "a", areaKey: "k", nominalScale: 30 };

function lcms(viz = {}) {
  const entry = { raw: LCMS.raw, objInfo: LCMS.objInfo, labels: LCMS.labels, isHistogram: true, sentinel: false, scale: 30 };
  return lineResult({ id: "l", name: "LCMS" }, chartParams({ kind: "ee", viz }), entry, CTX);
}

test("quantile: port of 1variables.js quantile", () => {
  assert.equal(quantile([1, 2, 3, 4], 0.5), 2.5);
  assert.equal(quantile([4, 1, 3], 0), 1);
  assert.equal(quantile([4, 1, 3], 1), 4);
});

test("chartFigure: a collection draws one line per class with gaps as null and class colors", () => {
  const r = lcms();
  const { traces, layout } = chartFigure(r, THEME, {}, {});
  assert.equal(traces.length, r.data.columns.length);
  traces.forEach((t, i) => {
    assert.deepEqual(t.x, LCMS.labels);
    assert.equal(t.mode, "lines+markers");
    assert.equal(t.type, undefined);
    assert.equal(t.y.length, r.data.rows.length);
    if (r.data.colors[i]) assert.equal(t.line.color, r.data.colors[i]);
  });
  assert.equal(layout.hovermode, "closest");
  assert.equal(layout.xaxis.showgrid, true);
  assert.equal(layout.yaxis.title.text, "% Area");
  assert.equal(layout.font.color, THEME.ink);
  assert.equal(layout.paper_bgcolor, "rgba(0,0,0,0)");
  // a gap stays a gap
  const gap = { ...r, data: { ...r.data, rows: r.data.rows.map((row, i) => (i === 1 ? { ...row, values: row.values.map(() => null) } : row)) } };
  assert.equal(chartFigure(gap, THEME, {}, {}).traces[0].y[1], null);
});

test("chartFigure: chartType, rangeSlider, hovermode, showGrid and yAxisLabel are honored", () => {
  const r = lcms({ areaChartParams: { chartType: "stacked-bar", rangeSlider: true, hovermode: "x unified", showGrid: false, yAxisLabel: "Share" } });
  const { traces, layout } = chartFigure(r, THEME, {}, {});
  assert.equal(traces[0].type, "bar");
  assert.equal(layout.barmode, "stack");
  assert.deepEqual(layout.xaxis.rangeslider, {});
  assert.equal(layout.hovermode, "x unified");
  assert.equal(layout.xaxis.showgrid, false);
  assert.equal(layout.yaxis.title.text, "Share");
  const sl = chartFigure(lcms({ areaChartParams: { chartType: "stacked-line" } }), THEME, {}, {});
  assert.equal(sl.traces[0].stackgroup, 0);
});

test("chartFigure: names are text (escaped), cut at chartLabelMaxLength and broken at chartLabelMaxWidth", () => {
  const r = lcms({ areaChartParams: { chartLabelMaxWidth: 4, chartLabelMaxLength: 8 } });
  const named = { ...r, data: { ...r.data, columns: ["<b>Trees</b> & more", ...r.data.columns.slice(1)] } };
  const { traces } = chartFigure(named, THEME, {}, {});
  assert.equal(traces[0].name, "&lt;b&gt;T<br>rees");
});

test("chartFigure: a single image is a bar chart, top barChartMaxClasses classes", () => {
  const entry = { raw: NLCD.raw, objInfo: NLCD.objInfo, labels: [], isHistogram: true, sentinel: false, scale: 30 };
  const r = lineResult({ id: "n", name: "NLCD" }, chartParams({ kind: "ee", viz: { areaChartParams: { barChartMaxClasses: 3 } } }), entry, CTX);
  const { traces, layout } = chartFigure(r, THEME, {}, {});
  assert.equal(traces.length, 1);
  assert.equal(traces[0].type, "bar");
  const b = barData(r);
  const vals = r.data.rows[0].values;
  const min = quantile(vals.slice(), 1 - 3 / vals.length);
  assert.equal(b.names.length, vals.filter((v) => v > min).length);
  assert.ok(b.names.length <= 3);
  // long class names lay the bars out horizontally (port of makeChart)
  assert.equal(b.orientation, "h");
  assert.equal(traces[0].orientation, "h");
  assert.equal(layout.xaxis.title.text, "% Area");
});

test("chartFigure: yLabelFontSize from chart settings sizes the tick labels", () => {
  const { layout } = chartFigure(lcms(), THEME, { yLabelFontSize: 14 }, {});
  assert.equal(layout.yaxis.tickfont.size, 14);
  assert.equal(layout.xaxis.tickfont.size, 14);
});

test("sankeyGraph: nodes per period and class that carry flow, links re-indexed, colors kept", () => {
  const entry = { raw: SANKEY.raw, objInfo: SANKEY.objInfo, band: SANKEY.band, periods: SANKEY.periods, scale: 30 };
  const r = sankeyResult({ id: "s", name: "LCMS" }, chartParams({ kind: "ee", viz: { sankey: true } }), entry, CTX);
  const g = sankeyGraph(r);
  assert.equal(g.links.length, r.data.links.length);
  assert.deepEqual(g.columns, ["2016-2018", "2020-2022"]);
  const used = new Set(r.data.links.flatMap((l) => [l.source, l.target]));
  assert.equal(g.nodes.length, used.size);
  g.links.forEach((l, i) => {
    const src = r.data.links[i];
    assert.equal(g.nodes[l.source].color, src.source_color);
    assert.equal(g.nodes[l.target].color, src.target_color);
    assert.equal(l.sourceColor, src.source_color);
    assert.equal(l.targetColor, src.target_color);
    assert.equal(l.value, src.value);
    assert.equal(g.nodes[l.source].period, "2016-2018");
    assert.equal(g.nodes[l.target].period, "2020-2022");
    assert.equal(src.source_name, "2016-2018 " + g.nodes[l.source].name);
  });
});

test("sankey labels: outer columns only", () => {
  const cols = 3;
  assert.equal(nodeLabelShown({ col: 0, y0: 0, y1: 20 }, cols), true);
  assert.equal(nodeLabelShown({ col: 1, y0: 0, y1: 20 }, cols), false);
  assert.equal(nodeLabelShown({ col: 2, y0: 0, y1: 20 }, cols), true);
  assert.equal(nodeLabelShown({ col: 2, y0: 0, y1: 4 }, cols), false, "too thin to label");
});

test("linkTip: source, target and value with the unit", () => {
  const t = linkTip({ source: { name: "Trees", period: "2016-2018" }, target: { name: "Shrubs", period: "2020-2022" }, value: 12.5 }, "%");
  assert.deepEqual(t, ["Trees (2016-2018) → Shrubs (2020-2022)", "12.5 %"]);
});

test("sankeyGraph: classes per column come from the class values (charts.py offsets)", () => {
  const r = {
    data: {
      classNames: ["A", "B"], // fewer names than values
      classValues: [1, 2, 3],
      classPalette: ["#111111", "#222222", "#333333"],
      periods: ["2000", "2010"],
      links: [{ source: 2, target: 3 + 0, value: 5, source_color: "#333333", target_color: "#111111", source_name: "2000 3", target_name: "2010 A" }],
    },
  };
  const g = sankeyGraph(r);
  assert.deepEqual(g.nodes.map((n) => [n.period, n.col]), [["2000", 0], ["2010", 1]]);
  assert.equal(g.nodes[1].name, "A");
  assert.equal(g.nodes[0].color, "#333333");
});

test("saved image: titled with the card title, then area, years and grid (the unit is on the y axis)", () => {
  const theme = { ink: "#111", mute: "#777", font: "Roboto" };
  const r = { title: "LCMS <Land> over time", data: { isCollection: true, rows: [{ x: "2015" }, { x: "2016" }, { x: "2023" }], areaLabel: "Map view", yLabel: "% Area", nominalScale: 30 } };
  const t = pngTitle(r, theme);
  assert.ok(t.text.startsWith("LCMS &lt;Land&gt; over time<br>"), t.text); // names are text
  assert.match(t.text, /Map view, 2015-2023, 30 m grid<\/span>$/);
  // a single date has no year span
  const one = pngTitle({ title: "NLCD", data: { isCollection: false, rows: [{ x: "Trees" }], areaLabel: "a", yLabel: "ha", nominalScale: 30 } }, theme);
  assert.match(one.text, /<span[^>]*>a, 30 m grid<\/span>$/);
  assert.equal(pngTitle({ data: {} }, theme), null);
});

test("saved image: a legend for charts over time only", () => {
  const theme = { ink: "#111" };
  assert.equal(pngLegend([{ mode: "lines+markers" }, { mode: "lines+markers" }], theme).showlegend, true);
  assert.equal(pngLegend([{ type: "bar" }], theme).showlegend, false);
});

test("saved Sankey image: titled with the card title, then area, periods, unit and grid", () => {
  const r = { title: "LCMS Land Cover transitions", data: { periods: ["2016-2018", "2018-2020", "2020-2022"], areaLabel: "Map view", areaFormat: "Hectares", unitText: "ha", nominalScale: 30 } };
  assert.deepEqual(sankeyTitle(r), { title: "LCMS Land Cover transitions", sub: "Map view, 2016-2022, Hectares, 30 m grid" });
  assert.equal(sankeyTitle({ data: {} }), null);
});

test("saved Sankey image: title lines wrap to the chart width", () => {
  const measure = (x) => x.length * 10; // 10 px a character
  assert.deepEqual(wrapText("Map view (1, 2), 2016 to 2022, Hectares", 160, measure), ["Map view (1, 2),", "2016 to 2022,", "Hectares"]);
  assert.deepEqual(wrapText("short", 160, measure), ["short"]);
  // a word longer than the width gets its own line rather than vanishing
  assert.deepEqual(wrapText("a verylongwordthatoverflows b", 100, measure), ["a", "verylongwordthatoverflows", "b"]);
});

test("a saved Sankey is drawn at the line and bar charts' width, its type sized for it", () => {
  // on screen: the card's width, the sizes it always had
  assert.deepEqual(sankeySizes(300), { W: 300, H: 216, font: 10, colFont: 10, nodeWidth: 9, nodePadding: 7, minLabel: 10, top: 18 });
  assert.equal(sankeySizes(100).W, 240);
  // saved: 900 px wide, as the line and bar charts are (plotly.js chartPng),
  // with type and nodes in proportion, not a small card scaled up
  assert.equal(SANKEY_PNG_WIDTH, 900);
  const big = sankeySizes(SANKEY_PNG_WIDTH, { saved: true });
  assert.equal(big.W, 900);
  assert.equal(big.H, 600);
  assert.ok(big.font >= 12 && big.font <= 14, big.font);
  assert.ok(big.colFont >= 12, big.colFont);
  assert.ok(big.nodeWidth > 9 && big.nodePadding > 7, big);
  assert.equal(big.minLabel, big.font);
  assert.ok(big.top >= big.colFont + 8, big);
  // a node too short for its label hides it, at either size
  assert.equal(nodeLabelShown({ col: 0, y0: 0, y1: 11 }, 3, big.minLabel), false);
  assert.equal(nodeLabelShown({ col: 0, y0: 0, y1: 14 }, 3, big.minLabel), true);
});

// ---- saved as HTML ----
import { plotlyHtml } from "../../../src/georest/view/static/js/charts/plotly.js";
import { sankeyHtml } from "../../../src/georest/view/static/js/charts/sankey.js";

test("a chart as HTML: a page that draws it with the same Plotly version, data safe inside the script", () => {
  const html = plotlyHtml({ data: [{ x: [1, 2], y: [3, 4], name: "</script><b>x</b>" }], layout: { title: { text: "A & B" }, width: 900, height: 600 } },
    { title: "LCMS <over> time", version: "2.35.2", solid: "#faf8f6" });
  assert.match(html, /^<!doctype html>/);
  assert.match(html, /<title>LCMS &lt;over&gt; time<\/title>/);
  assert.match(html, /<script src="https:\/\/cdn\.plot\.ly\/plotly-2\.35\.2\.min\.js"><\/script>/);
  assert.equal((html.match(/<\/script>/g) || []).length, 2); // the trace name cannot close the script
  assert.match(html, /\u003c\/script>/);
  const json = JSON.parse(/const figure = (.*);\n/.exec(html)[1]);
  assert.equal(json.data[0].name, "</script><b>x</b>");
  // the page sizes the chart to the window
  assert.equal(json.layout.width, undefined);
  assert.equal(json.layout.autosize, true);
  assert.match(html, /background:#faf8f6/);
});

test("a Sankey chart as HTML: its drawing inside a titled page", () => {
  const html = sankeyHtml('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', { title: "Land & cover", solid: "#111111" });
  assert.match(html, /^<!doctype html>/);
  assert.match(html, /<title>Land &amp; cover<\/title>/);
  assert.match(html, /<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" width="10" height="10"><\/svg>/);
  assert.match(html, /background:#111111/);
});

import { legendClick } from "../../../src/georest/view/static/js/charts/plotly.js";

test("an area chart's legend: a click toggles one line", () => {
  const names = ["Trees", "Grass", "Water"];
  let hidden = legendClick(new Set(), names, "Grass", false);
  assert.deepEqual([...hidden], ["Grass"]);
  hidden = legendClick(hidden, names, "Grass", false);
  assert.deepEqual([...hidden], []);
});

test("an area chart's legend: a double click shows only that line, and again shows them all", () => {
  const names = ["Trees", "Grass", "Water"];
  let hidden = legendClick(new Set(["Trees"]), names, "Water", true);
  assert.deepEqual([...hidden].sort(), ["Grass", "Trees"]);
  hidden = legendClick(hidden, names, "Water", true);
  assert.deepEqual([...hidden], []);
});

test("an area chart draws its hidden lines as legend-only", () => {
  const r = { data: { isCollection: true, columns: ["Trees", "Grass"], colors: ["#0a0", "#cc0"], rows: [{ x: "2020", values: [1, 2] }],
                      precision: {}, settings: { chartType: "line", chartLabelMaxLength: 100, chartLabelMaxWidth: 40, showGrid: true, hovermode: "x" } } };
  const theme = { series: ["#111"], mute: "#888", line: "#ddd", ink: "#000", solid: "#fff", font: "sans" };
  const { traces } = chartFigure(r, theme, {}, { hidden: new Set(["Grass"]) });
  assert.deepEqual(traces.map((t) => t.visible), [true, "legendonly"]);
});

import { savedLayout, SAVED_MARGIN, tipText } from "../../../src/georest/view/static/js/charts/sankey.js";

test("a saved Sankey has a margin left and right, and its title starts where the diagram does", () => {
  assert.equal(SAVED_MARGIN, 32); // 2rem
  const L = savedLayout(900, 600, { titleLines: 1, subLines: 1 });
  assert.equal(L.width, 900 + 2 * 32);
  assert.equal(L.chartX, 32);
  assert.equal(L.titleX, L.chartX);
  assert.equal(L.textWidth, 900); // the title wraps to the diagram's width
  assert.ok(L.head > 0 && L.height === 600 + L.head);
  const untitled = savedLayout(900, 600, { titleLines: 0, subLines: 0 });
  assert.equal(untitled.head, 0);
  assert.equal(untitled.width, 964);
});

test("a saved Sankey's hover text is the live chart's tooltip, one line each", () => {
  assert.equal(tipText(["Forest (2001) → Pasture (2012)", "12.5 % Area"]), "Forest (2001) → Pasture (2012)\n12.5 % Area");
});

test("a Sankey page brightens the flow under the pointer, as the live chart does", () => {
  const html = sankeyHtml('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', { title: "x" });
  assert.match(html, /path\.link:hover\{stroke-opacity:0?\.9\}/);
});
