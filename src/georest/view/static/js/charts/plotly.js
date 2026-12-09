// Area charts with Plotly: one line per class over time, or bars for a
// single image. Port of lcms-viewer area-charting.js makeChart, themed from
// the CSS tokens (the original's fixed background and fonts are dropped).
// Class names are text: escaped before Plotly's own line breaks go in.
import { smartToFixed } from "../util.js";
import { downloadUrl } from "./theme.js";

// port of 1variables.js quantile
export function quantile(arr, q) {
  const sorted = arr.slice().sort((a, b) => a - b);
  const pos = (sorted.length - 1) * q;
  const base = Math.floor(pos);
  const rest = pos - base;
  if (sorted[base + 1] !== undefined) return sorted[base] + rest * (sorted[base + 1] - sorted[base]);
  return sorted[base];
}

const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

// port of makeChart's name.slice(0, chartLabelMaxLength).chunk(chartLabelMaxWidth).join("<br>")
function chunks(name, maxLength, maxWidth) {
  const s = String(name).slice(0, maxLength);
  return s.match(new RegExp(".{1," + Math.max(1, maxWidth) + "}", "g")) || [""];
}
export function plotName(name, maxLength = 100, maxWidth = 40) {
  return chunks(name, maxLength, maxWidth).map(esc).join("<br>");
}

const roundFor = (prec) => (v) => (v === null || v === undefined ? null : smartToFixed(v, prec.chartDecimalProportion, prec.chartPrecision));

// port of makeChart's single-image branch: the top barChartMaxClasses
// classes, bars laid out horizontally when labels are long.
export function barData(r) {
  const d = r.data;
  const st = d.settings;
  const round = roundFor(d.precision || {});
  const values = d.rows.length ? d.rows[0].values : [];
  let z = d.columns.map((c, i) => [chunks(c, st.chartLabelMaxLength, st.chartLabelMaxWidth).join("<br>"), values[i], d.colors[i], c]);
  if (z.length > st.barChartMaxClasses) {
    const pctlCut = 1 - st.barChartMaxClasses / z.length;
    const min = quantile(values.map((v) => (v === null ? 0 : v)), pctlCut);
    z = z.filter((row) => row[1] > min);
  }
  const maxLabelLen = Math.max(0, ...z.map((row) => row[0].length));
  const orientation = maxLabelLen > z.length || maxLabelLen > 6 ? "h" : "v";
  return {
    names: z.map((row) => plotName(row[3], st.chartLabelMaxLength, st.chartLabelMaxWidth)),
    rawNames: z.map((row) => row[3]),
    values: z.map((row) => round(row[1])),
    colors: z.map((row) => row[2]),
    orientation,
  };
}

const fill = (colors, theme) => colors.map((c, i) => c || theme.series[i % theme.series.length]);

// The Plotly figure for a chart result. chartSettings: the yLabel* globals.
export function chartFigure(r, theme, chartSettings = {}, opts = {}) {
  const d = r.data;
  const st = d.settings;
  const round = roundFor(d.precision || {});
  const fontSize = chartSettings.yLabelFontSize || 10;
  const tick = { size: fontSize, color: theme.mute };
  const axisTitle = (text) => ({ text: text || "", font: { size: 11, color: theme.mute } });
  const axis = { showgrid: st.showGrid, gridcolor: theme.line, zerolinecolor: theme.line, linecolor: theme.line, tickfont: tick, automargin: true };
  let traces;
  let xTitle;
  let yTitle;
  if (d.isCollection) {
    const colors = fill(d.colors, theme);
    const stack = st.chartType.indexOf("stack") > -1;
    const bar = st.chartType.indexOf("bar") > -1;
    const x = d.rows.map((row) => row.x);
    traces = d.columns.map((c, i) => ({
      x,
      y: d.rows.map((row) => round(row.values[i])),
      stackgroup: stack ? 0 : undefined,
      type: bar ? "bar" : undefined,
      mode: "lines+markers",
      visible: opts.hidden && opts.hidden.has(c) ? "legendonly" : true,
      name: plotName(c, st.chartLabelMaxLength, st.chartLabelMaxWidth),
      hovertemplate: "%{x}<br>%{fullData.name}: %{y}<extra></extra>",
      line: { color: colors[i], width: 1.5 },
      marker: { color: colors[i], size: 4 },
    }));
    xTitle = d.xLabel;
    yTitle = d.yLabel;
  } else {
    const b = barData(r);
    const h = b.orientation === "h";
    traces = [
      {
        type: "bar",
        orientation: b.orientation,
        x: h ? b.values : b.names,
        y: h ? b.names : b.values,
        name: esc(d.layerName),
        marker: { color: fill(b.colors, theme) },
        hovertemplate: (h ? "%{y}: %{x}" : "%{x}: %{y}") + "<extra></extra>",
      },
    ];
    xTitle = h ? d.yLabel : d.xLabel;
    yTitle = h ? d.xLabel : d.yLabel;
  }
  const layout = {
    hovermode: st.hovermode,
    barmode: st.chartType.indexOf("stack") > -1 ? "stack" : undefined,
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { family: theme.font, color: theme.ink, size: 11 },
    hoverlabel: { bgcolor: theme.solid, bordercolor: theme.line, font: { color: theme.ink, family: theme.font } },
    showlegend: false,
    margin: { l: 44, r: 10, t: 8, b: 40, pad: 2 },
    height: opts.big ? 520 : 240,
    xaxis: { ...axis, tickangle: d.isCollection ? 45 : "auto", rangeslider: st.rangeSlider ? {} : null, title: axisTitle(xTitle) },
    yaxis: { ...axis, title: axisTitle(yTitle) },
  };
  return { traces, layout, config: { displayModeBar: false, responsive: true, scrollZoom: false } };
}

// The legend under a chart: a swatch and the class name (text) per series.
// A legend under the chart names a series' lines. A single date's bar chart
// names its classes on its axis: no legend.
export const needsLegend = (r) => !!(r && r.data && r.data.isCollection);

// Which lines are hidden after a click on the legend entry `name`: a click
// hides or shows that line; a double click shows only it, or, when it is
// already the only one shown, shows them all (as Plotly's own legend does).
export function legendClick(hidden, names, name, double) {
  const next = new Set(hidden);
  if (!double) {
    if (next.has(name)) next.delete(name);
    else next.add(name);
    return next;
  }
  const onlyShown = names.every((n) => (n === name) !== next.has(n));
  if (onlyShown) return new Set();
  return new Set(names.filter((n) => n !== name));
}

// A double click is two clicks first: a click waits this long for a second.
const DOUBLE_CLICK_MS = 250;

function legendEl(r, theme, hidden, onPick) {
  const d = r.data;
  const names = d.isCollection ? d.columns : barData(r).rawNames;
  const colors = fill(d.isCollection ? d.colors : barData(r).colors, theme);
  const box = document.createElement("div");
  box.className = "legend-mini";
  names.forEach((n, i) => {
    const s = document.createElement("span");
    const sw = document.createElement("i");
    sw.style.background = colors[i];
    s.append(sw, document.createTextNode(String(n)));
    if (d.isCollection && onPick) {
      s.className = hidden.has(n) ? "legend-pick off" : "legend-pick";
      s.title = "Click to hide or show; double click to show only this";
      let timer = null;
      s.addEventListener("click", (e) => {
        if (e.detail > 1) return; // the double click handles it
        timer = setTimeout(() => onPick(n, false), DOUBLE_CLICK_MS);
      });
      s.addEventListener("dblclick", () => {
        clearTimeout(timer);
        onPick(n, true);
      });
    }
    box.appendChild(s);
  });
  return box;
}

// Draw a chart result into el: the Plotly chart and its legend.
export function renderChart(el, r, theme, chartSettings = {}, opts = {}) {
  if (!window.Plotly) return null;
  let plotEl = el.querySelector(".achart-plot");
  if (!plotEl) {
    plotEl = document.createElement("div");
    plotEl.className = "achart-plot";
    el.replaceChildren(plotEl);
  }
  // the lines hidden from the legend, kept on the card through redraws
  if (!el._hiddenLines || el._hiddenFor !== r) {
    el._hiddenLines = new Set();
    el._hiddenFor = r;
  }
  const hidden = el._hiddenLines;
  const { traces, layout, config } = chartFigure(r, theme, chartSettings, { ...opts, hidden });
  window.Plotly.react(plotEl, traces, layout, config);
  const old = el.querySelector(".legend-mini");
  if (!needsLegend(r)) {
    if (old) old.remove();
    return plotEl;
  }
  const leg = legendEl(r, theme, hidden, (name, double) => {
    el._hiddenLines = legendClick(el._hiddenLines, r.data.columns, name, double);
    renderChart(el, r, theme, chartSettings, opts);
  });
  if (old) old.replaceWith(leg);
  else el.appendChild(leg);
  return plotEl;
}

// The saved image's legend. On screen the legend is HTML under the chart
// (legendEl), which a Plotly image does not include, so the image draws
// Plotly's own, under the plot. Charts over time have one trace per class
// (with a mode); a single date's bar chart names its classes on the axis.
export function pngLegend(data, theme) {
  if (!data.some((t) => t.mode)) return { showlegend: false };
  return {
    showlegend: true,
    legend: { orientation: "h", x: 0, xanchor: "left", y: -0.18, yanchor: "top", font: { color: theme.ink, size: 11 }, bgcolor: "rgba(0,0,0,0)" },
  };
}

// The saved image's title. The original (area-charting.js makeChart) titled
// it "layer<br>area"; on screen the card heading says what the chart is, so
// the image carries it too: the card's title, then a smaller line with what
// the image cannot otherwise say (the area, the years, the grid). The unit is
// left out: the y axis already names it.
export function pngTitle(r, theme) {
  const d = (r && r.data) || {};
  const span = d.isCollection && d.rows && d.rows.length ? (d.rows.length > 1 ? `${d.rows[0].x}-${d.rows[d.rows.length - 1].x}` : String(d.rows[0].x)) : "";
  const sub = [d.areaLabel, span, d.nominalScale ? `${d.nominalScale} m grid` : ""].filter((x) => x !== undefined && x !== null && String(x).trim() !== "");
  const head = esc((r && r.title) || d.layerName || "");
  if (!head) return null;
  const text = sub.length ? `${head}<br><span style="font-size:12px;color:${theme.mute}">${esc(sub.join(", "))}</span>` : head;
  return { text, x: 0.01, xanchor: "left", y: 0.97, yanchor: "top", font: { size: 17, color: theme.ink, family: theme.font } };
}

// The chart's formats to save: a picture (PNG), a drawing (SVG) and a page
// that draws it again, interactive (HTML).
export const IMAGE_FORMATS = [
  { key: "png", label: "PNG", ext: ".png" },
  { key: "svg", label: "SVG", ext: ".svg" },
  { key: "html", label: "HTML", ext: ".html" },
];

const htmlText = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
// JSON safe inside a script element: no "</script>", no "<!--".
const scriptJson = (v) => JSON.stringify(v).replace(/</g, "\\u003c");

// A Plotly figure as a page of its own: the same Plotly version from its
// CDN, the figure sized to the window, on the theme's background.
export function plotlyHtml(figure, { title = "", version = "", solid = "#ffffff" } = {}) {
  const { width, height, ...layout } = figure.layout || {};
  const fig = { data: figure.data || [], layout: { ...layout, autosize: true } };
  return [
    "<!doctype html>",
    '<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
    `<title>${htmlText(title)}</title>`,
    `<style>html,body{margin:0;height:100%;background:${solid}}#chart{width:100%;height:100vh}</style>`,
    `<script src="https://cdn.plot.ly/plotly-${version || "2.27.0"}.min.js"></script>`,
    '</head><body><div id="chart"></div><script>',
    `const figure = ${scriptJson(fig)};`,
    'Plotly.newPlot("chart", figure.data, figure.layout, { responsive: true, displaylogo: false });',
    "</script></body></html>",
    "",
  ].join("\n");
}

// A Plotly chart's figure as saved: the card's traces and layout with the
// title, the legend the card shows as HTML, and the theme's solid ground.
function savedFigure(plotEl, theme, r) {
  const width = 900;
  const height = 600;
  const title = r ? pngTitle(r, theme) : null;
  const margin = { ...(plotEl.layout.margin || {}), t: title ? 72 : 20, l: 60, r: 24 };
  const layout = { ...plotEl.layout, ...pngLegend(plotEl.data, theme), title: title || plotEl.layout.title, margin, paper_bgcolor: theme.solid, plot_bgcolor: theme.solid, width, height };
  return { data: plotEl.data, layout };
}

// Save a Plotly chart as PNG (twice the pixels: the original scaled fonts,
// lines and margins by 2 for the same crispness; Plotly's scale does it in
// one step), SVG, or HTML. el: the chart (or its card body); r: its result,
// for the title (null: the chart's own title).
export async function chartImage(el, filename, theme, r, format = "png") {
  const plotEl = el && (el.classList.contains("achart-plot") || el.classList.contains("js-plotly-plot") ? el : el.querySelector(".achart-plot, .js-plotly-plot"));
  if (!window.Plotly || !plotEl || !plotEl.data) return null;
  const fig = savedFigure(plotEl, theme, r);
  if (format === "html") {
    const title = (r && (r.title || (r.data && r.data.layerName))) || filename;
    const html = plotlyHtml(fig, { title, version: window.Plotly.version, solid: theme.solid });
    const url = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }));
    downloadUrl(url, filename + ".html");
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return url;
  }
  const svg = format === "svg";
  const { width, height } = fig.layout;
  const url = await window.Plotly.toImage(fig, { format: svg ? "svg" : "png", width, height, scale: svg ? 1 : 2 });
  downloadUrl(url, filename + (svg ? ".svg" : ".png"));
  return url;
}
export const chartPng = (el, filename, theme, r) => chartImage(el, filename, theme, r, "png");

// ---- figures: a query or chart card that brings its own Plotly traces ----

// A figure's layout with the viewer's theme: transparent ground, the theme's
// font and ink, grid lines in its line color. The figure's own settings
// (titles, barmode, ranges) are kept.
export function figureLayout(layout, theme) {
  layout = layout || {};
  const axis = (a) => ({ gridcolor: theme.line, zerolinecolor: theme.line, linecolor: theme.line, automargin: true,
    tickfont: { size: 10, color: theme.mute }, ...(a || {}),
    title: { font: { size: 11, color: theme.mute }, ...((a && a.title) || {}) } });
  const out = {
    margin: { l: 48, r: 12, t: 8, b: 40 },
    showlegend: false,
    ...layout,
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { family: theme.font, color: theme.ink, size: 11 },
    xaxis: axis(layout.xaxis),
    yaxis: axis(layout.yaxis),
  };
  // a 3D figure's axes: the same, with no panes filled behind them
  if (layout.scene) {
    const s = layout.scene;
    const axis3 = (a) => ({ ...axis(a), showbackground: false, color: theme.mute });
    out.scene = { ...s, bgcolor: "rgba(0,0,0,0)", xaxis: axis3(s.xaxis), yaxis: axis3(s.yaxis), zaxis: axis3(s.zaxis) };
  }
  return out;
}

// Draw a figure result (r.data.traces, r.data.layout) into el.
export function renderFigure(el, r, theme, opts = {}) {
  if (!window.Plotly) return null;
  const layout = figureLayout(r.data.layout, theme);
  if (opts.big) layout.height = 560;
  window.Plotly.react(el, r.data.traces, layout, { displayModeBar: false, responsive: true });
  return el;
}
