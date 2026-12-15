"""Wind layers' viz: the speed field and the particles, for geeViz's Earth
Engine wind and georest's COG wind alike.

Moved from geeViz.weather so the two cannot drift apart: the particle viz
carries the tile encoding the viewer decodes with, and a mismatch would not
throw, it would draw winds wrong by a scale and offset that still look like
weather. Pure: no Earth Engine, no numpy.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

from ..sources._viz import (
    SPEED_UNITS,
    WIND_TILE_MAX_MS,
    WIND_TILE_MIN_MS,
    speed_direction,
    speed_units,
)

__all__ = ["DEFAULT_MAX_SPEED", "DEFAULT_SPEED_PALETTE", "SPEED_UNITS", "WIND_PALETTE", "WIND_TILE_MAX_MS",
           "WIND_TILE_MIN_MS", "merged_wind_viz", "speed_direction", "speed_units", "wind_vizzes"]


#: Sensible full-scale wind for the speed raster, per unit. A stretch
#: that does not follow the unit is the fastest way to a map that is
#: entirely dark blue (0..15 read as km/h) or entirely red (0..54 read
#: as m/s).
#:
#: Each is the same physical wind (~15 m/s) rounded to a clean number in
#: its own unit; ``test_default_stretch_follows_the_unit`` holds them
#: within 2 m/s of each other, so a unit added here without a default --
#: or with a careless one -- fails rather than painting a flat map.
#:
#: Note this is roughly HALF windy.com's default full scale of 60 kt.
#: The palette is shared with them (:data:`WIND_PALETTE`) but the
#: stretch is not, so the same field reads about twice as windy here:
#: an 8.7 m/s wind sits 58% up this ramp and 28% up windy's. That is a
#: deliberate choice -- it spends more of the ramp on the speeds most
#: maps actually contain -- but pass ``viz["max"]`` of 30 m/s, 111 km/h,
#: 69 mi/h or 60 kt when the point is to compare the two side by side.
DEFAULT_MAX_SPEED = {"m/s": 15.0, "km/hr": 54.0, "mi/hr": 34.0, "kt": 30.0}


def _hex(rgb):
    """``(r, g, b)`` 0-255 to ``#rrggbb``."""
    r, g, b = (int(round(c)) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


#: Wind speed, read off windy.com's own legend so a geeViz wind map and
#: a windy map of the same hour are comparable at a glance.
#:
#: Calibrated against windy's scale, whose labelled stops are 0, 3, 5,
#: 10, 15, 20 and 30 m/s -- so the palette is designed for a 0..30 m/s
#: stretch. :data:`DEFAULT_MAX_SPEED` is deliberately tighter than that
#: (15 m/s), which spends more of the ramp on the speeds most maps
#: actually contain; pass ``viz["max"]`` to widen it back out.
WIND_PALETTE = tuple(_hex(c) for c in [
    (61, 110, 163), (74, 148, 170), (74, 146, 148), (77, 142, 124),
    (76, 164, 76), (103, 164, 54), (162, 135, 64), (162, 109, 92),
    (141, 63, 92), (151, 75, 145), (95, 100, 160), (91, 136, 161),
    (91, 136, 161)])


#: What an unconfigured wind layer paints with.
DEFAULT_SPEED_PALETTE = WIND_PALETTE


def _rgb_of(color):
    """``#rgb`` / ``#rrggbb`` / ``rrggbb`` to an ``(r, g, b)`` triple.

    Only used to build the legend swatch. The CLIENT parses
    ``particleColor`` itself for drawing, so this is a second reader of
    the same value rather than the authority on it -- which is why it
    falls back to white rather than raising: a legend chip is not worth
    failing a map layer over.
    """
    c = str(color).strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, IndexError):
        return (255, 255, 255)


def _particle_swatch(rgb, opacity, taper, head_boost, max_width,
                     palette=None, ramp_opacity=0.5, wide=False):
    """A CSS background that draws the particle itself, in miniature.

    The viewer renders a class legend entry as
    ``<span style='border:...;background:<value>'>``, and ``addColorHash``
    passes any value that is not a bare hex straight through. So a
    gradient reaches the swatch through the EXISTING legend path — no
    new rendering code, and the entry keeps the border and spacing every
    other legend row has.

    The stops come from the same numbers ``wind-particles.js`` draws
    with, so the key cannot drift from the map: alpha along the trail is
    ``opacity * t**taper``, and the leading band is boosted to
    ``opacity * headBoost``, which is what makes the tip read as a
    highlight rather than merely the widest part.

Underneath it sits the layer's own SPEED RAMP, at low opacity. That
    is not decoration either -- it is the second half of what the layer
    shows. On the map the particles are always drawn over that ramp, so
    a swatch on a flat ground shows the comet in a context it never
    actually appears in, and a white comet on the legend's white ground
    shows nothing at all. Low opacity because the ramp here is a
    backdrop, not a reading: the speed raster has its own color-bar
    entry and that is the one to measure against.

    Args:
        rgb: the particle color, as an ``(r, g, b)`` triple.
        opacity, taper, head_boost, max_width: the same numbers
            ``wind-particles.js`` draws the trail with, so the key
            cannot drift from the map.
        palette: the speed ramp, as hex strings. Falls back to a flat
            dark chip when absent.
        ramp_opacity: alpha on that ramp, 0-1. 0.5 by default, chosen
            by rendering the alternatives: below about 0.4 the ramp
            stops reading as the ramp and a white comet -- the default
            color -- loses its contrast against it, while at 1.0 the
            swatch is indistinguishable from the speed layer's own
            color bar and invites being read as one.
    """
    r, g, b = rgb

    def _rgba(a):
        return f"rgba({r},{g},{b},{min(1.0, max(0.0, a)):.2f})"

    # Tail at 8% so the streak is inset from the border, head at 88%.
    stops = []
    for pct in (8, 30, 50, 70, 84):
        t = (pct - 8) / (88 - 8)
        stops.append(f"{_rgba(opacity * (t ** taper))} {pct}%")
    stops.insert(0, f"{_rgba(0)} 0%")
    stops.append(f"{_rgba(min(1.0, opacity * head_boost))} 88%")
    stops.append(f"{_rgba(0)} 92%")

    # The streak's thickness IS particleMaxWidth, floored at 2 so a
    # hairline default is still visible in a 12 px tall swatch.
    thick = max(2, int(round(max_width)))
    comet = (f"linear-gradient(90deg, {', '.join(stops)}) "
             f"center / 100% {thick}px no-repeat")

    # When this entry IS the color bar -- the grouped layer has only
    # one -- it needs a bar's proportions, not a chip's.
    #
    # The width rides through the same value slot as the background,
    # because that slot is the only thing this side controls: the
    # viewer writes `background:${value};` into the span's style, so a
    # value that closes with `; width: ...` contributes further
    # declarations to the same rule. Blunt, but it keeps the legend
    # entirely in the layer's own hands rather than requiring a
    # stylesheet change in a bundle shared with every other viewer.
    tail = "; width: 132px; height: 13px; vertical-align: middle" if wide else ""

    # Accept either shape. `speed_viz["palette"]` is a COMMA STRING --
    # that is what Earth Engine's viz wants -- while windSpeedPalette is
    # a list. Iterating the string yields single CHARACTERS, each of
    # which _rgb_of reads as an invalid hex and answers white for, so
    # the swatch came out blank with no error anywhere. Splitting first
    # makes the caller's choice stop mattering.
    if isinstance(palette, str):
        palette = palette.split(",")
    pal = [c for c in (palette or []) if str(c).strip()]
    if len(pal) < 2:
        return f"{comet}, #24303a{tail}"

    # The ramp, spread across the swatch in the same order the color
    # bar runs. Alpha is baked per stop rather than set on the element:
    # the comet has to stay at full strength, and one opacity on the
    # span would fade both.
    n = len(pal) - 1
    ramp = ", ".join(
        "rgba({},{},{},{:.2f}) {:.0f}%".format(
            *_rgb_of(c), ramp_opacity, i * 100.0 / n)
        for i, c in enumerate(pal))
    return f"{comet}, linear-gradient(90deg, {ramp}){tail}"


def _clamp01(value, name):
    """An opacity, as a float in [0, 1].

    Out-of-range is worth catching rather than clamping silently: 0-100
    is the other convention people arrive with, and ``opacity=80`` would
    otherwise pin to 1 and look exactly like the bug this whole change
    fixes -- a value that was set and did nothing.
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"{name} must be a number between 0 and 1, got {value!r}")
    if not 0.0 <= v <= 1.0:
        raise ValueError(
            f"{name} must be between 0 and 1, got {v!r}"
            + (" (opacities here are fractions, not percentages)"
               if v > 1 else ""))
    return v


def wind_vizzes(viz):
    """The two viz dicts ``addWindLayer`` and ``addWindTimeLapse`` share.

    Pure: no ``Map``, no ``ee`` call. Extracted so the single-frame
    and time-lapse entry points cannot drift apart -- the particle
    dict carries the tile encoding bounds the client decodes with,
    and a copy of that in two places would not throw when it
    diverged, it would yield winds wrong by a scale and offset,
    which still look like weather.

    Returns ``(speed_viz, particle_viz)``.
    """
    viz = dict(viz or {})
    # Two bases the rest of the particle defaults hang off. Resolved
    # here so that setting only the base moves everything derived from
    # it, rather than leaving a half-scaled taper or lifetime range.
    # particleLineWidth is the old name for particleStrokeWeight and is
    # still honored.
    stroke_weight = viz.get("particleStrokeWeight",
                            viz.get("particleLineWidth", 1.1))
    max_age = viz.get("particleMaxAge", 45)
    units = speed_units(viz.get("units", "km/hr"))
    vmin = viz.get("min", 0)
    vmax = viz.get("max", DEFAULT_MAX_SPEED[units])
    # The particle speed bounds ARE the raster stretch.
    #
    # They used to be two separate numbers in m/s while the stretch was
    # in `units`, so `units='km/hr', max=30` saturated the color ramp at
    # 8.3 m/s while particles went on lengthening to a fixed 45. Past
    # `max` the raster is one flat color, and a streak still growing
    # there claims a difference the map has stopped showing; below `min`
    # the same in reverse. Deriving both leaves one speed knob --
    # `particleSpeed`, in pixels per frame per m/s -- and the stretch
    # decides where the ramp starts and stops.
    #
    # SPEED_UNITS holds the multiplier FROM m/s, so dividing converts
    # back: 100 mi/hr -> 44.7 m/s, 54 km/hr -> 15 m/s.
    vmax_ms = float(vmax) / SPEED_UNITS[units]
    vmin_ms = float(vmin) / SPEED_UNITS[units]

    # A stretch starting at 0 -- which is nearly every wind map -- would
    # mean no floor at all, and length is proportional to speed, so a
    # light breeze draws a one-pixel dot and a calm map reads as broken.
    # 1 m/s in that case, not 1 of whatever `units` happens to be: the
    # bounds are m/s throughout, and 1 mi/hr would put the dots back.
    #
    # The `> 0` also catches a negative `min`, which is not a speed --
    # no separate clamp needed for it.
    floor_ms = vmin_ms if vmin_ms > 0 else 1.0
    # An inverted or degenerate stretch must not invert the clamp.
    floor_ms = min(floor_ms, vmax_ms)

    palette = viz.get("palette", DEFAULT_SPEED_PALETTE)
    if isinstance(palette, str):
        palette = [c.strip() for c in palette.split(",")]
    pal_csv = ",".join(c.lstrip("#") for c in palette)

    # ---- opacity -------------------------------------------------------
    # A wind layer draws TWO things, so a single number has to say which
    # one it means. ``opacity`` is the master and means both: it is where
    # each of the two dimmers starts, so ``opacity=0.8`` shows a speed
    # field and a flow that are each at 0.8, which is what anyone setting
    # it on an ordinary layer would expect.
    #
    # Neither of these dicts used to carry ``opacity`` at all, so a
    # caller's value was dropped on the floor here and the viewer
    # defaulted both to 1 -- setting it appeared to do nothing whatsoever.
    #
    # ``windSpeedOpacity`` overrides it for the raster alone, and is the
    # counterpart to ``particleOpacity``: one per thing drawn.
    #
    # Clamped, because the canvas alpha and the slider both live in
    # [0, 1] and an out-of-range value silently pins to an end rather
    # than reporting itself.
    master_opacity = _clamp01(viz.get("opacity", 1), "opacity")
    speed_opacity = _clamp01(viz.get("windSpeedOpacity", master_opacity),
                             "windSpeedOpacity")

    speed_viz = {
        "layerType": "geeImage",
        "bands": "speed",
        "min": vmin, "max": vmax,
        "palette": pal_csv,
        "opacity": speed_opacity,
        "canQuery": True,
        "addToLegend": True,
        "yLabel": "Wind speed (" + units + ")",
        "legendLabelLeftBefore": "Calm",
        "legendLabelRightAfter": " " + units,
    }

    # 2. The particle layer. A real geeImage layer, so the viewer mints
    #    tiles for it and gives it a panel entry -- but the RGB is never
    #    shown. wind-particles.js hides it and reads those tiles
    #    numerically instead.

    particle_viz = {
        "layerType": "geeImage",
        "windParticles": True,
        "windTileMin": WIND_TILE_MIN_MS,
        "windTileMax": WIND_TILE_MAX_MS,
        "windUnits": units,
        # The master, not ``speed_opacity``. Ungrouped, this IS the
        # particle layer's own opacity slider.
        "opacity": master_opacity,
        "canQuery": False,          # the speed raster answers clicks
        # One swatch, in the particle color.
        #
        # The layer had no legend entry at all, which left an animated
        # field on the map with nothing in the key explaining it -- and
        # two wind layers up at once were indistinguishable. The viewer
        # builds a class entry per key of classLegendDict for any
        # non-vector layer, which is exactly one line here.
        #
        # The value is a CSS background rather than a hex, so the swatch
        # is a small comet in the particle's own color instead of a
        # flat chip. ``addColorHash`` only prepends '#' to a bare hex,
        # so this reaches the span untouched.
        "addToLegend": True,
        "classLegendDict": {
            viz.get("particleLegendLabel", "Wind direction (animated)"):
                _particle_swatch(
                    _rgb_of(viz.get("particleColor", "#fff")),
                    viz.get("particleOpacity", 0.9),
                    viz.get("particleTaper", 2.1),
                    viz.get("particleHeadBoost", 1.6),
                    viz.get("particleMaxWidth", stroke_weight * 1.5),
                    palette=palette,
                    ramp_opacity=viz.get("particleLegendRampOpacity", 0.5)),
        },
        # ---- color ---------------------------------------------
        "particleColor": viz.get("particleColor", "#fff"),
        "particleOpacity": viz.get("particleOpacity", 0.9),

        # ---- count ---------------------------------------------
        # Derived from canvas WIDTH, not from zoom: a wider canvas has
        # more room to fill, and that is the whole of it. ~3000 on a
        # 1700 px canvas. The count used to compound with zoom, which
        # was really compensating for streak length growing with zoom;
        # length is held constant on screen now, so density should be
        # too, and the zoom term only thinned the field where it was
        # already densest.
        #
        # NOT sent unless the caller asked for it -- stamping a number
        # here would pin the count and the width derivation would never
        # run. This is the one particle key that is deliberately absent
        # by default.
        **({"particleCount": viz["particleCount"]}
           if viz.get("particleCount") is not None else {}),
        "particleDensity": viz.get("particleDensity", 1.2),
        # Where particles START. "random" (default) scatters them, which
        # is what a flow field usually wants -- the eye reads the
        # streaks, not their origins. "grid" is a strict lattice and
        # "randomGrid" the same lattice under one random offset, both of
        # which trade that for even coverage, the way a barb or quiver
        # plot is laid out.
        "particleLayout": viz.get("particleLayout", "random"),

        # ---- size ----------------------------------------------
        # strokeWeight is the base; min/max size are absolute pixel
        # widths at tail and head, defaulting to a fraction of it so
        # changing the weight alone scales the whole taper.
        "particleStrokeWeight": stroke_weight,
        # WIDTH is across the streak; LENGTH along it is
        # particleTrailLength. Named for what they measure.
        "particleMinWidth": viz.get("particleMinWidth", stroke_weight * 0.45),
        "particleMaxWidth": viz.get("particleMaxWidth", stroke_weight * 1.5),

        # ---- shape ---------------------------------------------
        # trailLength * the per-frame step IS the streak length. It
        # replaced a canvas fade constant, which could give length or a
        # bright head but never both: a fade slow enough for a long
        # trail is nearly flat over its first twenty frames.
        "particleTrailLength": viz.get("particleTrailLength", 13),
        "particleTaper": viz.get("particleTaper", 2.1),
        "particleHeadBoost": viz.get("particleHeadBoost", 1.6),
        "particleLineCap": viz.get("particleLineCap", "round"),

        # ---- speed ---------------------------------------------
        # Pixels per frame per m/s of wind, at the equator. One number
        # where there were two: screen speed was
        # speedFactor * 2**(zoomRef - zoom) / metersPerPixel, and
        # metersPerPixel is 156543 * cos(lat) / 2**zoom -- the powers of
        # two cancel exactly, leaving a constant over cos(lat). Zoom does
        # not appear, which is the same thing as saying a streak is the
        # same size on screen at every zoom.
        "particleSpeed": viz.get("particleSpeed", 0.5),
        # Apparent-speed floor and ceiling in m/s, applied to the
        # advection only. Streak length is proportional to wind speed,
        # so without a floor a light breeze draws a one-pixel dot and a
        # calm map reads as a broken map; without a ceiling a cyclone
        # core smears across the screen. Direction is untouched, and the
        # speed raster and click query still carry the truth.
        # The stretch, in m/s, for the client to clamp advection with.
        # NOT particle parameters -- there is nothing to set here that
        # `min`, `max` and `units` do not already say, and two loose m/s
        # numbers beside a stretch in some other unit is exactly the
        # contradiction this replaced. The name carries the unit because
        # the viz dict's own min/max are in `units`, not m/s.
        "windMinSpeedMs": floor_ms,
        "windMaxSpeedMs": vmax_ms,

        # The COLOR ramp, for a client that draws the speed field itself
        # rather than putting a second Earth Engine layer under the
        # particles -- see addWindTimeLapse. Deliberately not `min`,
        # `max` and `palette`: those reach getMapId, and the image these
        # ride on is already `visualize`d, so they would re-stretch an
        # RGB that is finished.
        #
        # Unclamped, unlike windMinSpeedMs above: the 1 m/s floor is an
        # advection floor, and applying it to the ramp would shift every
        # color on a stretch that starts at zero.
        "windRampMinMs": vmin_ms,
        "windRampMaxMs": vmax_ms,
        "windSpeedPalette": palette,

        # The same stretch in DISPLAY units, for the legend's end
        # labels. The m/s pair above is what the renderer clamps with;
        # these are what a reader sees, and deriving one from the other
        # in the client would mean shipping the unit conversion twice.
        "windRampMin": vmin,
        "windRampMax": vmax,

        # ---- lifetime ------------------------------------------
        # Each particle draws its own lifetime from
        # [particleMinAge, particleMaxAge], so short, medium and long
        # streaks coexist instead of one uniform comb. Set them equal
        # for a uniform look.
        "particleMaxAge": max_age,
        "particleMinAge": viz.get("particleMinAge", max_age * 0.25),
    }

    return speed_viz, particle_viz


def merged_wind_viz(viz, speed_viz, particle_viz, date_format=None):
    """The viz for ONE layer that draws the speed field and the flow.

    Shared by :func:`addWindLayer` and :func:`addWindTimeLapse` so the
    grouped form cannot drift between the single frame and the lapse.

    Built on ``particle_viz``, not ``speed_viz``, and that matters:
    ``bands``, ``min``, ``max`` and ``palette`` are forwarded to
    ``getMapId``, and the image underneath is already ``visualize``d --
    a finished 8-bit RGB. Applying a palette to it is an error in Earth
    Engine ("palette can only be used with single-band images"), and a
    re-stretch would corrupt the very u/v bytes the client decodes. The
    ramp travels under client-only names instead; see ``wind_vizzes``.
    """
    merged = dict(particle_viz)

    # The client draws the colored speed field from the same tiles.
    merged["windSpeedRaster"] = True

    # ---- the two dimmers ------------------------------------------
    # Grouped, there is one layer and two sliders. The viewer builds one
    # of them from ``opacity`` and it drives the SPEED RASTER, so that is
    # the value that goes there. The particle slider is ours, and it
    # starts wherever the master says.
    #
    # Both are live controls; these only say where they start. Keeping
    # each slider the single source of truth for its own canvas is why
    # they are two numbers rather than one number and a multiplier -- a
    # multiplier would put the handle at 0.8 while the thing it controls
    # renders at 0.4.
    merged["opacity"] = speed_viz["opacity"]
    merged["windParticleDim"] = particle_viz["opacity"]

    # The click query reads real weather, not the encoded bytes: geeViz
    # adds the Earth Engine speed/direction object as windQueryItem, and a
    # COG layer's query goes to the view server, which answers speed and
    # direction from u and v.
    merged["canQuery"] = True
    merged["yLabel"] = speed_viz["yLabel"]
    if date_format:
        merged["queryDateFormat"] = date_format

    # ONE legend entry, because there is now one layer.
    #
    # _particle_swatch already draws the comet OVER the speed ramp --
    # which is exactly what the map shows -- so the grouped layer needs
    # nothing else. At full ramp opacity it reads as the color bar it
    # has to stand in for, rather than as a backdrop behind the comet.
    merged["classLegendDict"] = {
        _speed_ramp_label(viz): _particle_swatch(
            _rgb_of(viz.get("particleColor", "#fff")),
            particle_viz["particleOpacity"],
            particle_viz["particleTaper"],
            particle_viz["particleHeadBoost"],
            particle_viz["particleMaxWidth"],
            # The LIST, not speed_viz["palette"] -- that one is the
            # comma string Earth Engine's viz takes.
            palette=particle_viz["windSpeedPalette"],
            ramp_opacity=1.0,
            wide=True,
        )
    }
    merged["addToLegend"] = True
    return merged


def _speed_ramp_label(viz):
    """The color bar's label: the stretch and the unit it is in."""
    # canonical units: an alias ("mph") used to raise KeyError here
    units = speed_units(viz.get("units", "km/hr"))
    vmin = viz.get("min", 0)
    vmax = viz["max"] if "max" in viz else DEFAULT_MAX_SPEED[units]
    return f"Wind speed {_trim(vmin)}-{_trim(vmax)} {units}"


def _trim(x):
    """5.0 -> '5'. A color-bar label is not the place for a float tail."""
    f = float(x)
    return str(int(f)) if f == int(f) else f"{f:g}"
