"""A report: one self-contained HTML page of findings, tables, charts and maps.

Built in the order things are added, so a notebook can close with the
handful of results worth keeping and hand the page to someone else::

    from georest import report

    r = report.Report("Snow cover, Colorado Front Range", subtitle="Winter 2023-24")
    r.text("Snow covered **62%** of the area at its peak, on January 31.")
    r.chart(fig, caption="Snow-covered area by date")      # a Plotly figure
    r.table(by_month, caption="Monthly snow-covered area")  # a DataFrame, every row
    r.map(Map, caption="Snow cover on January 31")           # a georest.view Map
    r.source("MODIS Snow Cover Daily", item_url, "Planetary Computer, modis-10A1-061")
    r.save("snow_report.html")

Text takes a small part of Markdown: paragraphs, ``#`` headings, ``-``
lists, ``**bold**``, ``*italic*``, `` `code` `` and ``[links](url)``.
Charts load Plotly once from its CDN. A map is the viewer's own page in a
frame, carrying its tiles and this georest's viewer (its scripts, styles
and logos) inline, so it draws the same whichever georest release is on the
CDN and whatever GEOREST_VIEW_ASSETS says. What still loads from the web is
the libraries: Plotly, and for a map Google Maps, d3 and Bootstrap's
styles. A map draws on Google Maps, whose key allows named sites (localhost
and georest.io for the key geoView ships with): open the report from a web
server, not from a file, to see it. In a notebook, the report shows itself
in a frame (its ``_repr_html_``), so ``display(r)`` or ending a cell with
``r`` shows the page as saved.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import datetime as _dt
import html as _html
import json
import pathlib
import re
from typing import Any

__all__ = ["Report"]

#: plotly.js when the installed plotly.py does not say which it is made for
PLOTLY_JS = "https://cdn.plot.ly/plotly-2.27.0.min.js"


def _plotly_js() -> str:
    """The plotly.js the installed plotly.py writes figures for: plotly.py 6 and
    later write numpy arrays as base64 typed arrays, which older plotly.js
    cannot read."""
    try:
        from plotly.offline import get_plotlyjs_version
        return f"https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js"
    except Exception:  # pragma: no cover - plotly missing or very old
        return PLOTLY_JS

_STYLE = """
:root { --ink: #1d2420; --muted: #5b665f; --line: #d9ded9; --ground: #ffffff; --band: #f3f5f2; --accent: #2f6b4f; }
@media (prefers-color-scheme: dark) {
  :root { --ink: #e6ebe7; --muted: #a3ada6; --line: #36403a; --ground: #151a17; --band: #1d2420; --accent: #7fc4a0; }
}
body { margin: 0; background: var(--ground); color: var(--ink);
       font: 16px/1.55 "Source Sans 3", "Segoe UI", system-ui, sans-serif; }
main { max-width: 980px; margin: 0 auto; padding: 32px 16px 64px; display: grid; gap: 18px; }
h1 { font-size: 2rem; line-height: 1.2; margin: 0; text-wrap: balance; }
h2 { font-size: 1.35rem; margin: 18px 0 0; border-top: 1px solid var(--line); padding-top: 18px; }
h3 { font-size: 1.1rem; margin: 6px 0 0; }
.sub { color: var(--muted); margin: 4px 0 0; }
p, ul { margin: 0; max-width: 70ch; }
a { color: var(--accent); }
code { font-family: Consolas, "SFMono-Regular", monospace; font-size: .92em; }
figure { margin: 0; display: grid; gap: 6px; }
figcaption { color: var(--muted); font-size: .92rem; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; font-variant-numeric: tabular-nums; font-size: .94rem; }
th, td { padding: 5px 10px; border-bottom: 1px solid var(--line); text-align: left; }
td.n, th.n { text-align: right; }
thead th { background: var(--band); }
iframe { width: 100%; border: 1px solid var(--line); border-radius: 4px; }
.note { color: var(--muted); font-size: .92rem; }
footer { color: var(--muted); font-size: .88rem; border-top: 1px solid var(--line); padding-top: 12px; }
"""


#: Under a map when the report is opened from a file, where Google Maps does not load.
_MAP_FROM_FILE = ("This map draws on Google Maps, which does not load in a page opened from a file. "
                  "Open the report from a web server, for example <code>python -m http.server</code> "
                  "in its folder and then http://localhost:8000.")

#: Frames each map's page from a blob URL (see Report.map).
_MAP_LOADER = """<script>
for (const data of document.querySelectorAll("script.map-page")) {
  const page = JSON.parse(data.textContent);
  data.previousElementSibling.src = URL.createObjectURL(new Blob([page], {type: "text/html"}));
  if (location.protocol === "file:") data.nextElementSibling.hidden = false;
}
</script>"""


def _inline(text: str) -> str:
    """Escaped text with **bold**, *italic*, `code` and [links](url)."""
    out = _html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
                 lambda m: f'<a href="{_html.escape(_html.unescape(m.group(2)), quote=True)}">{m.group(1)}</a>', out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"<em>\1</em>", out)
    return out


def markdown(text: str) -> str:
    """HTML for the small part of Markdown a report needs."""
    blocks = re.split(r"\n\s*\n", str(text).strip())
    out = []
    for block in blocks:
        lines = [ln.rstrip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        head = re.match(r"^(#{1,3})\s+(.*)$", lines[0])
        if head and len(lines) == 1:
            level = len(head.group(1)) + 1  # the report's own title is the h1
            out.append(f"<h{level}>{_inline(head.group(2))}</h{level}>")
        elif re.match(r"^\s*[-*]\s+", lines[0]):
            # an item runs on over the lines that do not start a new one
            items: list[str] = []
            for ln in lines:
                if re.match(r"^\s*[-*]\s+", ln):
                    items.append(re.sub(r"^\s*[-*]\s+", "", ln))
                else:
                    items[-1] += " " + ln.strip()
            out.append("<ul>" + "".join(f"<li>{_inline(item)}</li>" for item in items) + "</ul>")
        else:
            out.append(f"<p>{_inline(' '.join(ln.strip() for ln in lines))}</p>")
    return "\n".join(out)


def _number(v: Any) -> tuple[str, bool]:
    """A cell as text, and whether it is a number (right-aligned)."""
    try:
        import numpy as np
        if isinstance(v, np.generic):
            v = v.item()
    except ImportError:  # pragma: no cover
        pass
    if isinstance(v, bool) or v is None:
        return ("" if v is None else str(v)), False
    if isinstance(v, int):
        return f"{v:,}", True
    if isinstance(v, float):
        if v != v:  # NaN
            return "", True
        if v in (float("inf"), float("-inf")):   # an open-ended range's bound
            return ("inf" if v > 0 else "-inf"), True
        if v == int(v) and abs(v) >= 1000:
            return f"{int(v):,}", True
        digits = 2 if abs(v) >= 1 or v == 0 else 4
        text = f"{v:,.{digits}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".") if abs(v) < 1 else text
        return text, True
    return str(v), False


class Report:
    """A report page, built in order. See the module docstring."""

    def __init__(self, title: str, subtitle: str = "", *, author: str = ""):
        self.title = str(title)
        self.subtitle = str(subtitle or "")
        self.author = str(author or "")
        self._parts: list[str] = []
        self._sources: list[tuple[str, str, str]] = []
        self._plotly = False
        self._maps = False

    def heading(self, text: str) -> Report:
        """A section heading."""
        self._parts.append(f"<h2>{_inline(str(text))}</h2>")
        return self

    def text(self, markdown_text: str) -> Report:
        """Paragraphs, lists and headings, in the small Markdown the module docstring lists."""
        self._parts.append(markdown(markdown_text))
        return self

    def table(self, df: Any, caption: str = "", *, index: bool = False) -> Report:
        """A DataFrame (or anything pandas can make one of), every row and column.
        Numbers get thousands separators and are right-aligned."""
        import pandas as pd

        frame = df if isinstance(df, pd.DataFrame) else pd.DataFrame(df)
        if index:
            frame = frame.reset_index()
        cols = [str(c) for c in frame.columns]
        numeric = [pd.api.types.is_numeric_dtype(frame[c]) and not pd.api.types.is_bool_dtype(frame[c])
                   for c in frame.columns]
        head = "".join(f'<th class="{"n" if n else ""}">{_html.escape(c)}</th>' for c, n in zip(cols, numeric))
        rows = []
        for rec in frame.itertuples(index=False, name=None):
            cells = []
            for v in rec:
                text, is_num = _number(v)
                cells.append(f'<td class="{"n" if is_num else ""}">{_html.escape(text)}</td>')
            rows.append(f"<tr>{''.join(cells)}</tr>")
        cap = f"<figcaption>{_inline(caption)}</figcaption>" if caption else ""
        self._parts.append(f'<figure><div class="scroll"><table><thead><tr>{head}</tr></thead>'
                           f"<tbody>{''.join(rows)}</tbody></table></div>{cap}</figure>")
        return self

    def chart(self, figure: Any, caption: str = "", *, height: int | None = None) -> Report:
        """A Plotly figure (or its dict), interactive in the page."""
        fig = figure.to_plotly_json() if hasattr(figure, "to_plotly_json") else dict(figure)
        layout = dict(fig.get("layout") or {})
        layout.setdefault("autosize", True)
        if height:
            layout["height"] = int(height)
        n = sum(p.startswith("<figure><div class=\"chart\"") for p in self._parts)
        div = f"chart-{n}"
        from plotly.utils import PlotlyJSONEncoder

        data = json.dumps(fig.get("data") or [], cls=PlotlyJSONEncoder).replace("</", "<\\/")
        lay = json.dumps(layout, cls=PlotlyJSONEncoder).replace("</", "<\\/")
        cap = f"<figcaption>{_inline(caption)}</figcaption>" if caption else ""
        self._parts.append(
            f'<figure><div class="chart" id="{div}"></div>{cap}'
            f"<script>Plotly.newPlot({json.dumps(div)}, {data}, {lay}, "
            '{"responsive": true, "displaylogo": false});</script></figure>')
        self._plotly = True
        return self

    def map(self, m: Any, caption: str = "", *, height: int = 560, tile_budget: int | None = None) -> Report:
        """A georest.view Map as it is now, in a frame, with its tiles and
        georest's viewer inline (whatever GEOREST_VIEW_ASSETS says).

        ``tile_budget`` caps the raster tiles baked into the page (see the
        map's ``export_html``): lower it when a fine raster (lidar at a
        meter or two) makes the page too large."""
        from .view._page import self_contained

        page = (m.export_html(inline=True) if tile_budget is None
                else m.export_html(inline=True, tile_budget=int(tile_budget)))
        # the viewer goes with the map: the one on jsDelivr is the release's,
        # which a development copy is ahead of and an older release cannot
        # draw baked tiles with
        page = self_contained(page)
        cap = f"<figcaption>{_inline(caption)}</figcaption>" if caption else ""
        # The page rides along as JSON ("<" escaped, so nothing in it can end
        # the script) and is framed from a blob URL: a srcdoc frame's address
        # is about:srcdoc, which no Google Maps key allows.
        data = json.dumps(page).replace("<", "\\u003c")
        self._parts.append(f'<figure><iframe height="{int(height)}" title="Map"></iframe>'
                           f'<script type="application/json" class="map-page">{data}</script>'
                           f'<p class="note" hidden>{_MAP_FROM_FILE}</p>{cap}</figure>')
        self._maps = True
        return self

    def source(self, title: str, url: str = "", note: str = "") -> Report:
        """A data source, listed at the end of the report."""
        self._sources.append((str(title), str(url or ""), str(note or "")))
        return self

    def html(self) -> str:
        """The page."""
        sub = f'<p class="sub">{_inline(self.subtitle)}</p>' if self.subtitle else ""
        src = ""
        if self._sources:
            items = []
            for title, url, note in self._sources:
                name = (f'<a href="{_html.escape(url, quote=True)}">{_html.escape(title)}</a>' if url
                        else _html.escape(title))
                items.append(f"<li>{name}{': ' + _inline(note) if note else ''}</li>")
            src = f"<h2>Data sources</h2><ul>{''.join(items)}</ul>"
        made = _dt.date.today().isoformat()
        by = f" by {_html.escape(self.author)}" if self.author else ""
        script = f'<script src="{_plotly_js()}" charset="utf-8"></script>' if self._plotly else ""
        maps = _MAP_LOADER if self._maps else ""
        return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>{_html.escape(self.title)}</title><style>{_STYLE}</style>{script}</head>"
                f"<body><main><header><h1>{_html.escape(self.title)}</h1>{sub}</header>"
                + "\n".join(self._parts) + src +
                f"<footer>Made {made}{by} with georest.</footer></main>{maps}</body></html>\n")

    def save(self, path: str | pathlib.Path) -> pathlib.Path:
        """Write the page; returns its path."""
        p = pathlib.Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.html(), encoding="utf-8")
        return p

    def _repr_html_(self, height: int = 800) -> str:
        """The page in a frame of its own: inline, its styles would restyle the
        whole notebook."""
        return (f'<iframe srcdoc="{_html.escape(self.html(), quote=True)}" title="{_html.escape(self.title)}" '
                f'style="width:100%;height:{int(height)}px;border:1px solid #d9ded9"></iframe>')
