"""geeViz's viz dicts, turned into pixels for any raster source.

The same keys as Earth Engine layers in geeViz (bands, min, max, palette,
gamma, classLegendDict, autoViz), so one viz works for every source, plus
the wind encoding geeViz's particle layers decode, and ``db`` for radar
backscatter stored as linear power (min and max are then in decibels).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import dataclasses
import re

import numpy as np

#: The fixed m/s range u and v are stretched over into red and green, the
#: same as geeViz.weather.windTiles, so the viewer's particles decode COG
#: wind exactly as Earth Engine wind.
WIND_TILE_MIN_MS = -40.0
WIND_TILE_MAX_MS = 40.0

#: Multiplier from meters/second.
#:
#: ``kt`` is here because it is what wind is actually reported in
#: outside of research: METAR and TAF, NWS marine forecasts, every
#: aviation product, and windy.com's own default. A knot is one nautical
#: mile per hour and a nautical mile is defined as exactly 1852 m, so
#: the multiplier is exactly 3600/1852 -- not an approximation anyone
#: should retype.
SPEED_UNITS = {
    "m/s": 1.0,
    "km/hr": 3.6,
    "mi/hr": 2.236936292054402,
    "kt": 3600.0 / 1852.0,
}


#: Spellings people actually write, mapped to the keys above. "mph" is
#: how every weather product and every person writes miles per hour;
#: rejecting it cost a failed call and a retry in real sessions.
_SPEED_UNIT_ALIASES = {
    "mph": "mi/hr", "mi/h": "mi/hr", "mile/hr": "mi/hr", "miles/hr": "mi/hr",
    "kph": "km/hr", "km/h": "km/hr", "kmh": "km/hr", "kmph": "km/hr",
    "knot": "kt", "knots": "kt", "kts": "kt", "kn": "kt",
    "mps": "m/s", "m s-1": "m/s", "ms-1": "m/s",
}


def speed_units(units):
    """Canonical :data:`SPEED_UNITS` key for *units*, accepting common
    spellings (``"mph"``, ``"kph"``, ``"knots"``...) case-insensitively."""
    key = str(units).strip()
    if key in SPEED_UNITS:
        return key
    low = key.lower()
    for k in SPEED_UNITS:
        if k.lower() == low:
            return k
    if low in _SPEED_UNIT_ALIASES:
        return _SPEED_UNIT_ALIASES[low]
    raise ValueError(
        f"units must be one of {sorted(SPEED_UNITS)} "
        f"(also accepted: mph, kph, km/h, knots, kts, mps); got {units!r}")


def speed_direction(u, v, units="m/s"):
    """Wind speed in ``units`` and the direction it blows FROM, in degrees
    clockwise from north (meteorological convention), from u (toward the
    east) and v (toward the north) in m/s. Scalars or arrays; NaN stays NaN.

        >>> speed_direction(10, 0, "m/s")   # a west wind
        (10.0, 270.0)
    """
    u = np.asarray(u, dtype=float)
    v = np.asarray(v, dtype=float)
    speed = np.hypot(u, v) * SPEED_UNITS[speed_units(units)]
    direction = np.mod(np.degrees(np.arctan2(-u, -v)), 360.0)
    if speed.ndim == 0:
        return float(speed), float(direction)
    return speed, direction


_HEX = re.compile(r"^([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


@dataclasses.dataclass
class RenderPlan:
    """How a source's bands become RGBA. mode: palette, classes, rgb or wind."""
    mode: str
    bands: list
    mins: list = dataclasses.field(default_factory=list)
    maxs: list = dataclasses.field(default_factory=list)
    gamma: list = dataclasses.field(default_factory=list)
    palette: list = dataclasses.field(default_factory=list)
    class_colors: dict = dataclasses.field(default_factory=dict)
    class_names: dict = dataclasses.field(default_factory=dict)
    palette_alpha: list = dataclasses.field(default_factory=list)  # 0..255 per palette color
    class_alpha: dict = dataclasses.field(default_factory=dict)  # 0..255 per class value
    db: bool = False  # values are linear power, drawn and reported in decibels
    resampling: str = "nearest"  # how pixels are drawn between cells (display only)
    mask_below: float | None = None  # values below this are not drawn (display only)


def parse_rgba(c) -> tuple:
    """(r, g, b, a) from "rrggbb", "rrggbbaa", the short "rgb" and "rgba"
    forms, with or without "#". Alpha is 255 (opaque) unless given."""
    s = str(c).strip().lstrip("#")
    if not _HEX.match(s):
        raise ValueError(f"{c!r} is not a color: give hex like \"ff0000\" or \"#ff0000\", with two more "
                         "digits for transparency (\"ff000080\" is half transparent).")
    if len(s) in (3, 4):
        s = "".join(ch * 2 for ch in s)
    rgba = tuple(int(s[i:i + 2], 16) for i in range(0, len(s), 2))
    return rgba if len(rgba) == 4 else rgba + (255,)


def parse_color(c) -> tuple:
    """(r, g, b) from any color :func:`parse_rgba` reads (its alpha dropped)."""
    return parse_rgba(c)[:3]


def hex_of(rgb, alpha=255) -> str:
    """"rrggbb", or "rrggbbaa" when ``alpha`` is not opaque."""
    out = "{:02x}{:02x}{:02x}".format(*rgb[:3])
    return out if alpha >= 255 else out + "{:02x}".format(int(alpha))


def _list(v):
    if v is None:
        return None
    if isinstance(v, str):
        return [p.strip() for p in v.split(",") if p.strip()]
    return list(v)


def _per_band(v, n, name):
    vals = _list(v) if not isinstance(v, (int, float)) else [v]
    vals = [float(x) for x in vals]
    if len(vals) == 1:
        return vals * n
    if len(vals) != n:
        raise ValueError(f"{name} is one number or one per band ({n}); got {v!r}.")
    return vals


def to_db(x):
    """Decibels, 10 * log10(x), of linear power; NaN where x is not positive."""
    x = np.asarray(x, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(x > 0, 10.0 * np.log10(np.where(x > 0, x, 1.0)), np.nan)


#: ``resample`` values, as Earth Engine's ``image.resample``, to GDAL's names.
RESAMPLING = {"nearest": "nearest", "near": "nearest", "bilinear": "bilinear", "bicubic": "cubic", "cubic": "cubic"}


def _resampling(viz, mode):
    """GDAL's resampling for the viz's ``resample`` (display only: Query and
    Chart area always read the cells' own values)."""
    given = viz.get("resample")
    if given is None:
        return "nearest"
    name = RESAMPLING.get(str(given).strip().lower())
    if name is None:
        raise ValueError(f"resample is nearest (or near), bilinear or bicubic (or cubic); got {given!r}.")
    if name != "nearest" and mode == "classes":
        raise ValueError(f"resample={given!r} would blend class values into values that are no class; a class "
                         "layer is drawn with nearest.")
    return name


def plan_for(viz, info) -> RenderPlan:
    """The RenderPlan for a viz dict and the source it styles."""
    viz = dict(viz or {})
    plan = _plan_for(viz, info)
    plan.resampling = _resampling(viz, plan.mode)
    if viz.get("maskBelow") is not None:
        try:
            plan.mask_below = float(viz["maskBelow"])
        except (TypeError, ValueError):
            raise ValueError(f"maskBelow is a number (values below it are not drawn); got {viz['maskBelow']!r}.") from None
        if plan.mode == "classes":
            raise ValueError("maskBelow hides small values of a continuous layer; a class layer draws only its "
                             "classes already.")
    if viz.get("db"):
        if plan.mode not in ("palette", "rgb"):
            raise ValueError("db draws continuous values (radar backscatter as linear power) in decibels; "
                             f"it does not apply to a {plan.mode} layer.")
        plan.db = True
    return plan


def _plan_for(viz, info) -> RenderPlan:
    bands = _list(viz.get("bands"))
    if viz.get("windParticles"):
        bands = bands or ["u", "v"]
        _check_bands(bands, info)
        if len(bands) != 2:
            raise ValueError(f"A wind layer takes two bands, u and v; got {bands}.")
        return RenderPlan("wind", bands, [WIND_TILE_MIN_MS] * 2, [WIND_TILE_MAX_MS] * 2, [1.0, 1.0])
    bands = bands or [info.bands[0]]
    _check_bands(bands, info)
    gamma = viz.get("gamma", 1)
    if len(bands) == 3:
        if viz.get("min") is None or viz.get("max") is None:
            raise ValueError("Three bands are drawn as red, green and blue: the viz needs min and max "
                             "(a number, or one per band).")
        return RenderPlan("rgb", bands, _per_band(viz["min"], 3, "min"), _per_band(viz["max"], 3, "max"),
                          _per_band(gamma, 3, "gamma"))
    if len(bands) != 1:
        raise ValueError(f"A layer draws one or three bands (or two for wind); got {bands}.")
    band = bands[0]
    file_classes = (info.classes or {}).get(band) or {}
    legend = viz.get("classLegendDict")
    if legend:
        values = viz.get("cogClassValues")
        by_name = {name: v for v, (name, _c) in file_classes.items()}
        colors, names, alphas = {}, {}, {}
        for name, color in legend.items():
            if values and name in values:
                v = values[name]
            elif name in by_name:
                v = by_name[name]
            else:
                raise ValueError(f"classLegendDict names {name!r}, which is not a class in the file; give its "
                                 "value in cogClassValues ({name: value}).")
            rgba = parse_rgba(color)
            colors[int(v)], alphas[int(v)] = rgba[:3], rgba[3]
            names[int(v)] = name
        return RenderPlan("classes", bands, class_colors=colors, class_names=names, class_alpha=alphas)
    continuous = any(viz.get(k) is not None for k in ("min", "max", "palette"))
    if file_classes and (viz.get("autoViz") or not continuous):
        rgba = {int(v): parse_rgba(c) for v, (_n, c) in file_classes.items()}
        return RenderPlan("classes", bands, class_colors={v: c[:3] for v, c in rgba.items()},
                          class_names={int(v): n for v, (n, _c) in file_classes.items()},
                          class_alpha={v: c[3] for v, c in rgba.items()})
    if viz.get("min") is None or viz.get("max") is None:
        raise ValueError(f"Band {band!r} has no classes, so its viz needs min and max (and a palette), "
                         "for example {\"min\": 0, \"max\": 1, \"palette\": [\"000000\", \"ffffff\"]}.")
    rgba = [parse_rgba(c) for c in (_list(viz.get("palette")) or ["000000", "ffffff"])]
    return RenderPlan("palette", bands, [float(viz["min"])], [float(viz["max"])], [float(gamma)],
                      palette=[c[:3] for c in rgba], palette_alpha=[c[3] for c in rgba])


def _check_bands(bands, info):
    missing = [b for b in bands if b not in info.bands]
    if missing:
        raise ValueError(f"No band {', '.join(map(repr, missing))}; the bands are {list(info.bands)}.")


def _stretch(x, lo, hi, gamma=1.0):
    t = np.clip((x - lo) / (hi - lo) if hi != lo else np.zeros_like(x), 0.0, 1.0)
    if gamma and gamma != 1:
        t = t ** (1.0 / gamma)
    return t


def colorize(data, plan: RenderPlan) -> np.ndarray:
    """RGBA uint8 (4, rows, cols) for data (bands in plan order, masked where
    there is no data). Masked pixels, and values outside a class list, are
    transparent."""
    data = np.ma.asarray(data)
    vals = np.asarray(data.data, dtype=float)
    masked = np.ma.getmaskarray(data).any(axis=0)
    if plan.db:
        vals = to_db(vals)
        masked = masked | np.isnan(vals).any(axis=0)
    if plan.mask_below is not None:
        masked = masked | (vals[0] < plan.mask_below)
    # NaN is no data whether or not a mask says so (reprojected edges, files
    # that declare no nodata): transparent, and never cast to a byte
    nan = ~np.isfinite(vals)
    if nan.any():
        masked = masked | nan.any(axis=0)
        vals = np.where(nan, 0.0, vals)
    rows, cols = vals.shape[1:]
    out = np.zeros((4, rows, cols), np.uint8)
    if plan.mode == "palette":
        t = _stretch(vals[0], plan.mins[0], plan.maxs[0], plan.gamma[0])
        stops = np.linspace(0.0, 1.0, len(plan.palette)) if len(plan.palette) > 1 else np.array([0.0])
        for ch in range(3):
            chan = np.array([c[ch] for c in plan.palette], float)
            out[ch] = np.round(np.interp(t, stops, chan) if len(chan) > 1 else np.full(t.shape, chan[0]))
        given = np.array(plan.palette_alpha or [255] * len(plan.palette), float)
        alpha = np.where(masked, 0, np.round(np.interp(t, stops, given) if len(given) > 1
                                             else np.full(t.shape, given[0])))
    elif plan.mode == "classes":
        alpha = np.zeros((rows, cols), float)
        for v, rgb in plan.class_colors.items():
            hit = vals[0] == v
            for ch in range(3):
                out[ch][hit] = rgb[ch]
            alpha[hit] = plan.class_alpha.get(v, 255)
        alpha[masked] = 0
    elif plan.mode in ("rgb", "wind"):
        for ch in range(len(plan.bands)):
            out[ch] = np.round(_stretch(vals[ch], plan.mins[ch], plan.maxs[ch], plan.gamma[ch]) * 255)
        alpha = np.where(masked, 0, 255)
    else:
        raise ValueError(f"unknown render mode {plan.mode!r}")
    out[3] = np.asarray(alpha, float).astype(np.uint8)
    out[:3][:, out[3] == 0] = 0
    return out


def legend_viz(plan: RenderPlan, info) -> dict:
    """The viz a map document carries for the legend and the viewer."""
    if plan.mode == "classes":
        order = sorted(plan.class_colors)
        return {"classLegendDict": {plan.class_names[v]: hex_of(plan.class_colors[v], plan.class_alpha.get(v, 255))
                                    for v in order},
                "cogClassValues": {plan.class_names[v]: v for v in order}}
    if plan.mode == "palette":
        num = lambda x: int(x) if float(x).is_integer() else x  # noqa: E731
        alphas = plan.palette_alpha or [255] * len(plan.palette)
        out = {"palette": [hex_of(c, a) for c, a in zip(plan.palette, alphas)], "min": num(plan.mins[0]),
               "max": num(plan.maxs[0])}
        return {**out, "db": True} if plan.db else out
    return {"db": True} if plan.db else {}
