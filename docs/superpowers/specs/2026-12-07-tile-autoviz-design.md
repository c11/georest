# Tile services that describe themselves: autoViz for tile layers

## Intent

The user's words: "For tile services, is it possible to have an
autoViz:True that then does what the gibs example does automatically
underneath for getting the class names, values, and colors, visualize
them, legend, query, etc?"

The "Tile services, charted from their pixels" section of
`examples/geoview_starter.ipynb` writes about 40 lines by hand to make a
GIBS layer useful: it builds the WMTS tile URL with the right
`GoogleMapsCompatible_Level<N>`, downloads the product's colormap XML,
turns its legend entries into `classLegendDict`, and samples its value
ranges into a `palette` with `min` and `max`. Only then do the legend,
Query and Chart area work. `autoViz: True` makes georest do all of that
from the tile URL, for GIBS and for any other service that publishes
its colors.

## Goals

- `Map.addLayer(url, {"autoViz": True})`, `Map.addTileLayer(url,
  {"autoViz": True})` and `Map.addTimeLapse(url_with_{time}, {"autoViz":
  True, "times": [...]})` fill in, from the service's own metadata:
  - `classLegendDict` (`{class name: color}`) for a classified product;
  - `palette`, `min`, `max` (and `units` when published) for a continuous
    product;
  - `colorValues`, the exact value or value range of every color the
    service draws, so Query reports the service's own value for the
    clicked color, not a value read back along a ramp;
  - `maxZoom`, from the service's deepest tile level (GIBS's
    `GoogleMapsCompatible_Level<N>`, an ArcGIS cache's LODs);
  - the layer's title as its name when no name is given.
- Services covered in this release:
  - **NASA GIBS** (WMTS, `gibs.earthdata.nasa.gov`): the layer's entry in
    the WMTS capabilities document gives its colormap (`ows:Metadata`
    with the GIBS colormap role, v1.3 preferred), tile matrix set and
    time dimension. Classified colormaps (`LegendEntry` with `tooltip`)
    become `classLegendDict`; continuous ones (`ColorMapEntry` value
    ranges) become `palette`/`min`/`max` and `colorValues`. Transparent
    and "no data" entries are left out of the legend and named in
    `colorValues` as no data.
  - **Any OGC WMTS** whose capabilities link a colormap the same way
    (GIBS's format is the only colormap format read); others give
    `maxZoom`, title and times only.
  - **ArcGIS MapServer and ImageServer tiles** (`.../MapServer/tile/
    {z}/{y}/{x}`): the service's `legend?f=json` labels with each
    swatch's color (the swatch image's dominant opaque color), plus the
    renderer's values where `drawingInfo` or the raster renderer gives
    them; `maxZoom` from `tileInfo.lods`.
  - **A GIBS layer by name**: `georest.tiles.gibs("MODIS_Terra_L3_NDVI_
    Monthly")` returns the tile template with `{time}` and the viz
    (autoViz already applied, `times` from the capabilities' time
    dimension), so the user never writes the WMTS pattern.
- The geoview starter's GIBS section is rewritten to use it; the
  hand-written colormap code goes. Its maps, legends, charts and the
  Iowa NDVI narrative stay.

## Non-goals

- Plain XYZ templates with no metadata (OpenStreetMap, most basemaps):
  `autoViz` says plainly that the service publishes no colors and leaves
  the viz as given. No guessing a legend from tile pixels.
- WMS `GetLegendGraphic` images: a picture of a legend, not data.
- Mapbox/TileJSON style legends (HTML strings), Mapbox vector tiles.
- Changing how Query or Chart area read tile pixels beyond using
  `colorValues`.

## Anti-goals

- No silent wrong legends: if the metadata cannot be read (service down,
  unknown colormap format), `autoViz` raises with what it tried, unless
  the user also gave the viz keys, in which case theirs are used and a
  warning names what failed.
- What the user gives wins: any key passed alongside `autoViz` (a
  `palette`, a `classLegendDict`, `maxZoom`) is kept; `autoViz` fills
  only what is missing.
- Never truncate a legend (the project rule): a 200-class colormap is a
  200-entry legend.

## Constraints

- Done in Python when the layer is added (the user chose this over the
  browser fetching it): no CORS limits, cacheable, testable. The browser
  receives ordinary viz keys; only `colorValues` is new to it.
- The GIBS capabilities document is 6.5 MB; it is fetched once per
  process per projection and cached on disk under `$GEOREST_CACHE/tiles`
  for a day. Colormaps are cached the same way.
- Saved pages (`export_html`) carry the resolved viz, so they need no
  network to show the legend.
- georest conventions: US English, no em dashes, no numbered sections,
  never truncate, live tests opt-in by environment variable, offline
  tests on recorded metadata.

## Approaches

1. **Python resolves the metadata when the layer is added (chosen by
   the user).**
2. The browser fetches the metadata: fails on every service without
   CORS (ArcGIS servers often lack it), and is harder to test.

## Design

- A new module `georest/tiles.py` (public as `georest.tiles`):
  - `describe(url) -> dict`: the viz keys a service publishes for that
    tile template (any of `classLegendDict`, `palette`, `min`, `max`,
    `units`, `colorValues`, `maxZoom`, `name`, `times`), `{}` for a plain
    XYZ service. Dispatches on the URL: GIBS host, a WMTS REST template
    (capabilities at the service root), ArcGIS `/tile/`.
  - `gibs(layer, projection="epsg3857") -> (template, viz)`.
  - `autoviz(url, viz) -> viz`: `describe` merged under the user's keys.
- `Map.addTileLayer`, `addLayer` (kind "xyz") and `addTimeLapse` (tile
  frames) call `autoviz` when `viz.get("autoViz")`; geeViz's Map gets the
  same through the shared `tile_viz` path, with a test in each repository.
- `colorValues`: a list of `[hex, value]` or `[hex, low, high]`, plus
  `[hex, null]` for no data. Query (`engine/tilequery.js`) reports the
  matching entry's value (or range, with `units`) when the clicked color
  is in it exactly, and falls back to today's nearest-class / ramp
  reading otherwise. Chart area's mean uses the entry's value (a range's
  middle) for exact matches.

## Left to the builder

- How to pick a swatch's color from an ArcGIS legend image (needs a PNG
  decoder; Pillow becomes a dependency, which the user allows: nothing
  is optional).
- Cache file layout and expiry details.
