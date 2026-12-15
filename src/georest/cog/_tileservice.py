"""A tile service's gray pictures read as data: each pixel's brightness, so
a map colors it with a ramp of its own (georest.tiles.brightness).

GDAL's WMS driver reads the tiles (as a TMS) and keeps each on disk for a
week, so a map, a Query and a chart over the same area fetch each tile once.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import dataclasses
import re
from xml.sax.saxutils import escape

from ._source import COGSource

#: Web Mercator's half width, in meters
_EDGE = 20037508.342789244


def _xml(template: str, max_zoom: int, cache: str) -> str:
    """The GDAL WMS description of a tile service: one band (a gray tile's
    brightness; a missing tile reads as 0), cached under ``cache``."""
    url = template.replace("{z}", "${z}").replace("{x}", "${x}").replace("{y}", "${y}")
    return (f'<GDAL_WMS><Service name="TMS"><ServerUrl>{escape(url)}</ServerUrl></Service>'
            f'<DataWindow><UpperLeftX>{-_EDGE}</UpperLeftX><UpperLeftY>{_EDGE}</UpperLeftY>'
            f'<LowerRightX>{_EDGE}</LowerRightX><LowerRightY>{-_EDGE}</LowerRightY>'
            f'<TileLevel>{int(max_zoom)}</TileLevel><TileCountX>1</TileCountX><TileCountY>1</TileCountY>'
            f'<YOrigin>top</YOrigin></DataWindow><Projection>EPSG:3857</Projection>'
            f'<BlockSizeX>256</BlockSizeX><BlockSizeY>256</BlockSizeY><BandsCount>1</BandsCount>'
            f'<ZeroBlockHttpCodes>204,404</ZeroBlockHttpCodes>'
            f'<Cache><Path>{escape(cache)}</Path></Cache></GDAL_WMS>')


def check_template(template: str) -> str:
    """``template`` when it is an XYZ template GDAL can read; ValueError
    naming what it lacks or has too much of."""
    if not all(k in template for k in ("{z}", "{x}", "{y}")):
        raise ValueError(f"A tile template with {{z}}, {{x}} and {{y}} is read as brightness; got {template!r}.")
    rest = sorted(set(re.findall(r"\{[^{}]*\}", template)) - {"{z}", "{x}", "{y}"})
    if rest:
        fill = " (give the date, as tiles.gibs's times list it)" if "{time}" in rest else ""
        raise ValueError(f"Fill {', '.join(rest)} in {template!r} first{fill}.")
    return template


class TileServiceSource(COGSource):
    """The brightness (0 to 255) of a tile service's pictures at its
    deepest level ``max_zoom``: each pixel's first band, which for gray
    tiles (night lights, hillshade, one-band imagery) is its brightness; 0
    where a tile is missing or transparent. Make one with
    ``georest.tiles.brightness``."""

    def __init__(self, template: str, max_zoom: int, cache: str, band: str = "brightness"):
        # not COGSource.__init__: a tile service is no file to check
        self.src = check_template(str(template))
        self.max_zoom = int(max_zoom)
        self.band = band
        self._linear = None
        self.gdal_env = {}
        self._signer = None
        self._expiry = None
        self.path = _xml(self.src, self.max_zoom, cache)
        self._info = None

    @property
    def reads_remote(self):
        return True

    def __repr__(self):
        return f"TileServiceSource({self.src!r}, max_zoom={self.max_zoom})"

    def describe(self):
        if self._info is None:
            self._info = dataclasses.replace(super().describe(), bands=(self.band,))
        return self._info
