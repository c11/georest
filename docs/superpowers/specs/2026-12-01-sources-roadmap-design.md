# geeViz's ways of working, for any REST geo source

## Intent

The user's goal, in their words: "as many of the paradigms that were done in
ee with geeviz to be available in georest for all restful geo formats."

geeViz made a set of things easy for Earth Engine data: put it on a map with
a legend, play it as a time lapse, click for a value series, chart a drawn
area, make a PNG, GIF or filmstrip, chart summaries by area, and put it all
in a report or PDF. Almost all of that is tied to Earth Engine today. georest
already reaches much of the public geo data that is not in Earth Engine
(ArcGIS services, USGS, NOAA, NIFC, the Forest Service), but only as tables
and a map of services. This work makes geeViz's ways of working apply to any
source georest can read: COGs anywhere, ArcGIS image, map and feature
services, GeoJSON and local files, and later STAC catalogs, without Earth
Engine.

Earth Engine stays fully supported: it becomes one source among several,
implemented in geeViz.

Most of this already exists in the map. The viewer already knows, per kind
of source, how to draw it, query a point and chart a drawn area, including
reading values from tile colors through a legend when a service only serves
pictures. This work carries that same idea from the map into analysis in
Python: the outputs that geeViz makes for Earth Engine, for every source
the map can show. As the user put it, almost every component has an
analogue in georest already.

## How it fits together

Every output geeViz makes needs only three things from its data:

- **describe**: bands, data type, nodata, classes (values, names, colors),
  extent, native resolution and, for a collection, its time steps.
- **render**: an image of an area at a size with a styling (viz), for one
  time step. Map tiles, PNG thumbnails, GIF and filmstrip frames, map charts
  and report figures are all renders.
- **sample**: numbers. Values at points, and summaries inside shapes
  (class areas or percentages, means and other statistics), per time step,
  as pandas DataFrames. Click charts, area charts, Sankey transitions,
  zonal tables and report charts are all samples.

So the design is one **source interface** in georest with those three
operations, implemented once per kind of source, and every output (the map,
charts, thumbnails, GIFs, filmstrips, reports, PDFs) written against the
interface only. A collection (time series) of sources is a source too, so a
source can answer a whole series in one request when its backend can (Earth
Engine reduces a collection in one call; a COG collection loops in threads).

### The source interface (georest.sources)

- `Source.describe() -> SourceInfo` (a dataclass: `bands`, `dtype`,
  `nodata`, `classes` per band as `{value: (name, color)}`, `bounds_4326`,
  `crs`, `resolution`, `kind` of `"raster"` or `"vector"`).
- `Source.render(bounds, crs, width, height, viz) -> numpy uint8 RGBA`.
- `Source.sample_points(lon, lat) -> DataFrame` (one row per point, a
  column per band).
- `Source.reduce(geometry, stat, scale=None) -> DataFrame`, where `stat` is
  `"histogram"` (class pixel counts and areas) or `"mean"` and the other
  statistics geeViz's charts use; the frame records the scale used.
- `Collection(items)` where items are `(time or label, Source)`; it has
  the same three operations returning one row (or frame) per item, with a
  default that loops in threads and a hook a backend overrides to do it in
  one request.
- Vector sources (feature services, GeoJSON, local vector files) implement
  the same interface: `render` draws features with a style (the same
  `styleParams` / `classProperty` rules as geeViz), `sample_points` returns
  the attributes of features under the point, and `reduce` summarizes
  attributes and areas of features intersecting a shape (counts or area by a
  class field, sums and means of numeric fields).
- `viz` keys are geeViz's (`bands`, `min`, `max`, `palette`, `gamma`,
  `classLegendDict`, `autoViz`, `styleParams`, `classProperty` and the class
  lists), so the same viz dict works for every source.
- The core interface needs only pandas and numpy; the outputs add a
  `georest[output]` extra (plotly, Pillow); each source
  kind brings its own extra (`georest[cog]` for rasterio, rio-tiler and
  rio-cogeo).

### Sources

- **COG** (local, `https://`, `s3://`, `gs://`): rio-tiler. Detailed in
  the COG layers design (`2026-11-30-cog-layers-design.md`), including the
  checks for files that are not COGs.
- **ArcGIS ImageServer**: `exportImage` to render, `identify` for points,
  `computeHistograms` / `computeStatisticsHistograms` for summaries,
  `rasterAttributeTable` and the service renderer for classes and legends,
  multidimensional `time` for collections. Many federal rasters are here
  (USGS 3DEP, NLCD and LCMS image services among them).
- **ArcGIS MapServer**: what it can answer depends on its endpoints, and
  the source uses the most direct one available, as the viewer does:
  - feature layers (`/MapServer/{n}/query`): real attributes and
    geometries, handled as a vector source;
  - raster layers on a dynamic service: `identify` gives real pixel values
    at points. A MapServer has no `computeHistograms` (that is an
    ImageServer operation), so an area summary is one `export` of the
    area's bounding box (PNG, at the largest size the service allows, its
    `maxImageWidth` / `maxImageHeight`), masked to the shape, with each
    pixel's class or value inferred from its color through the layer's
    legend (`/legend`) and counted by its ground area. When an ImageServer
    of the same name exists beside the MapServer, the result's note says
    so, since it would give real values; the source does not switch to it
    on its own, because the two can hold different data;
  - a cached tile service only, or any XYZ tile service with a legend: the
    viewer's Chart area method, ported to Python (`tilechart.js`). The
    tiles covering the area are downloaded at the highest zoom where they
    fit a tile cap (the viewer's is 64; Python can afford more, the builder
    sets it), mosaicked, masked to the shape, and every pixel counted by
    its ground area at its row's latitude. Thematic layers match each
    pixel to the nearest legend class (`tilequery.js`'s rule); continuous
    layers read the color back to a value along the palette ramp (a mean);
    with no legend, area by color. Time lapses pair pixels across frames
    for class transitions, as the viewer does. The zoom and ground
    resolution used are reported with the result.
  - Results inferred from colors are labeled as such in every output (a
    column in tables, a note on charts and report sections).
- **ArcGIS FeatureServer, GeoJSON and local vector files**: vector sources,
  using georest's existing ArcGIS query code.
- **Earth Engine** (in geeViz): `getThumbURL` / `getVideoThumbURL` to
  render, `reduceRegion` / `reduceRegions` to sample, image properties for
  classes. geeViz's existing code moves behind this interface; its outputs
  must not change.
- **Later:** STAC catalogs (Earth Search, Planetary Computer) as
  collections of COGs, which opens Landsat, Sentinel-2 and many other
  products without Earth Engine.

### Outputs (georest.output)

geeViz's `outputLib` splits at the interface. The Earth Engine-free parts
(themes, basemaps, scale bar, north arrow, inset map, title strip, frame
composition, GIF and PNG encoding, the chart builders that already take
DataFrames, the D3 Sankey, HTML-to-PNG, PDF, the `Report` layout) move into
`georest.output`. The parts that fetch from Earth Engine become the Earth
Engine source in geeViz. geeViz's public functions (`summarize_and_chart`,
`generate_gif`, `generate_filmstrip`, `generate_thumbs`,
`generate_map_chart`, `Report.add_section` and the rest) keep their names
and signatures and call georest's, the same way the viewer moved.

The outputs every source gets:

- The map: layers, legends, time lapses, wind particles, click series and
  drawn-area charts that use real values.
- Charts: time series, bar, donut, scatter, grouped bar, Sankey, multi
  feature time series, `summarize_and_chart`.
- Pictures: PNG thumbnails, GIFs, filmstrips, map charts and their GIFs,
  thumbnails by feature, with basemaps, legends, scale bars and insets.
- Reports: sections of maps, charts and tables, to HTML and PDF.
- Tables: point values and zonal statistics as DataFrames.

## Goals

1. One source interface; every output written against it.
2. COG, ArcGIS image, map and feature services, GeoJSON and local vector
   files as sources in georest; Earth Engine as a source in geeViz.
3. Every output in the list above works for every source that can support
   it, and says plainly when a result was inferred from colors.
4. geeViz's public API and outputs are unchanged; its tests pass.
5. HRRR, WindNinja and other weather data in georest produce COGs and so
   get every output.
6. Example notebooks in georest for each source and each output, on small
   committed test data plus verified public services.

## Non-goals (for now)

- Earth Engine-style lazy computation over any source (map algebra on the
  fly, server-side reducers over arbitrary graphs). The first steps of it
  (band math, time reductions, mosaics from STAC) are a later phase,
  computed to COGs for a bounded area.
- geeViz modules that only make sense with Earth Engine: asset, task and
  cloud storage managers, asset migration.
- Change detection algorithms (LandTrendr, CCDC) without Earth Engine.
  Their published outputs (LCMS) are reachable as ArcGIS image services and
  so are covered as sources.
- A hosted tile service (later, see the COG design).

## Anti-goals

- geeViz users see no change in behavior or output.
- No answer computed from colors when the data can be read; when an output
  has to use colors (an exported page, a tile-only service), it says so.
- georest's core install stays pandas-only; Earth Engine never becomes a
  georest dependency.
- No second copy of the chart, picture or report code drifting from the
  first.

## Approaches considered

1. **Move the output layer into georest behind a source interface
   (chosen).** One code path for every source; Earth Engine becomes one
   source in geeViz. Mirrors the earlier move of the viewer.
2. Add COG and ArcGIS support inside geeViz's `outputLib`. Less moving,
   but anyone without Earth Engine has to install it to make a chart.
3. A separate, smaller output layer in georest. Faster to start, two stacks
   that drift apart.

The user chose 1, with the widest reach: as many geeViz ways of working as
possible, for every REST geo format.

## Phases

Each phase gets its own detailed design before its plan, ships as a georest
release (and a geeViz release where geeViz changes), and keeps geeViz's
suite green.

1. **Source interface and COG source; COG layers on the map.** The COG
   layers design, with the server's tile, point and stats routes calling
   `render`, `sample_points` and `reduce` on the source. Test COGs and the
   COG map notebook.
2. **Outputs move to georest.output.** Charts, pictures and reports
   against the interface; the COG source gets them all; geeViz's
   `outputLib` becomes the Earth Engine source plus wrappers with
   unchanged output. The COG notebook gains charts, PNG, GIF, filmstrip and
   a report.
3. **HRRR and WindNinja in georest** (the COG design's HRRR section), with
   every output on their COGs.
4. **ArcGIS sources**: ImageServer, MapServer, FeatureServer, GeoJSON and
   local vector files, plus summary areas from REST (counties, states,
   national forests, watersheds, protected areas) to sit beside geeViz's
   `getSummaryAreasLib`. Notebooks per source.
5. **Derived and catalog sources**: band math and time reductions computed
   to COGs for an area, STAC collections (Landsat, Sentinel-2), and the
   workflows they open (indices, composites, fire severity from NIFC
   perimeters).
6. **Hosted tile service** (TiTiler on Cloud Run with link tokens).

## Decisions from the builder check

Settled by the designer (not the user) after a builder review; each is
marked so the user can overrule it.

- **"geeViz output unchanged" means the same pictures, kept by letting
  Earth Engine do its own work (designer's call).** The interface grows
  what every source needs anyway: `render(..., geometry=None, clip=False,
  outline=None, scale=None, transform=None)`, and a collection-level
  `render_frames(...)` hook. The Earth Engine source overrides the hooks to
  keep clipping, outline blending and `getVideoThumbURL` inside Earth
  Engine, as today; only the frame dressing (basemap, legend, scale bar,
  inset, title, encoding) is shared. Functions that return Earth Engine
  URLs (`get_thumb_url`, `get_animation_url`, `get_filmstrip_url`,
  `get_thumb_urls_by_feature`) stay in geeViz unchanged. Because geeViz has
  no golden-image tests for these outputs, phase 2 starts by adding them
  (reference PNGs, GIF frames and chart DataFrames captured before the move,
  compared with a small pixel tolerance) and they must pass after it.
- **Geometry and many features (designer's call).** Generic sources take
  GeoJSON-like input: a dict, or any object with `__geo_interface__`
  (shapely is not required). A source may also accept its native types:
  `ee.Geometry` and `ee.FeatureCollection` pass straight to the Earth
  Engine source, never converted on the client. Per-feature summaries are
  first class: `reduce(features, stat, label=..., **options)` returns one
  row per feature, with a threaded loop as the default and a single request
  where the backend can (Earth Engine's `reduceRegions`). `**options` is
  the escape hatch for options one source understands (`reducer`,
  `tile_scale`, `crs`, `transform` for Earth Engine); other sources reject
  options they do not know with a clear error rather than ignore them.
- **Report narratives move to georest too (user's decision; mechanics
  designer's call).** The user pointed out the narrative works from what any
  source produces (tables and PNG or GIF images), so georest's `Report`
  writes it, from any source. Gemini (`google-genai`) is an optional
  `georest[ai]` extra; without it, a report has no narrative and says so.
  `geeViz.llmUsage` is stdlib-only, so it moves to `georest.llmUsage`, and
  `geeViz.llmUsage` stays as the very same module object (an alias in
  `sys.modules`), so there is one usage registry and the agent's billing,
  which reads it, sees report calls exactly as today. The model default,
  key handling and `source="geeviz.reports"` label for geeViz reports stay
  as they are; a test in geeViz_agent confirms a report's tokens still reach
  the agent's usage capture. The outputs' other dependencies (plotly,
  Pillow, a Chrome for PDF) go in a `georest[output]` extra; the interface
  itself stays pandas and numpy.
- **Class transitions are a collection operation (designer's call).**
  `Collection.transitions(geometry, pairs, **options) -> DataFrame` (from
  class, to class, pixel count, area) for thematic collections, defined in
  phase 1 so the interface is fixed before the Earth Engine source exists.
  The default reads each pair's pixels together; the Earth Engine source
  overrides it with `prepare_sankey_data`'s single request.

## Left to the builder

- Module layout inside `georest.sources` and `georest.output`.
- How geeViz's existing per-function tests are split between the two
  repos, as long as both suites cover the moved code.
- The statistics list beyond histogram and mean, driven by what geeViz's
  charts use.
