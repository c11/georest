# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- `georest-mcp` runs on the MCP Python SDK 2 (`mcp>=2.3,<3`; `FastMCP` is now `MCPServer`), which speaks
  protocol 2026-07-28 and still serves clients that open with the initialize handshake. The SDK needs
  Python 3.10 or newer, so on 3.9 the `mcp` extra installs nothing and `georest-mcp` says why. The server
  now reports georest's version, a description and its website to clients.
- A failed tool call is now a result with `isError` set. Its text is the same
  `{"error": ..., "hint": ...}`, so the model still reads what to change, and a client can now tell it from
  data. An `earthquakes` search refused for size is one too.

### Fixed

- Every tool result crossed the wire twice. Read from `-> str`, the SDK advertised an output schema of
  `{"result": string}` and repeated the whole payload, as one escaped string, in `structuredContent`.
  The tools now declare no output schema and send their JSON once.
- The docs and the live MCP test counted 21 tools; the server has 23 (`source_coop_search` and
  `load_skill`).

## [0.7.1] - 2026-12-17

### Fixed

- A raster layer whose one band was named as a string (`{"bands": "nbr", "palette": [...]}`) had no legend:
  the map counted the name's letters as bands, so any name longer than one letter read as several bands and
  got no color ramp. A string is now one band, or several when comma-separated (`"B4,B3,B2"`).
- `lidar.rasters` ran out of memory on lidar of any size from LAZ or LAS files with no COPC index (most
  3DEP flights as The National Map serves them). Each file was decompressed whole and kept open for half an
  hour, and every point of a flight was gathered before gridding: two flights over a 9 square kilometer HOA,
  185 million points, ran out of memory with 8 GB free, and even split into six strips peaked near 8 GB.
  Each tile is now gridded as it is read and let go, keeping only running sums per cell (`lidar.PointGrid`,
  which `grid_points` now uses), and a file with no COPC index is read `lidar.WHOLE_FILE_CHUNK` points at a
  time, keeping only the area asked for. The same two flights now grid in one call at a 2.7 GB peak. At most
  `workers` tiles are read at once and none ahead of the gridding.
- A wind layer in an exported page (`export_html`, or a notebook map saved with baked tiles) drew no wind
  past the zoom it was baked to. The particles asked for u/v tiles as deep as `windMaxTileZoom`, which had
  not been baked. They now ask for the deepest zoom baked, scaled up. A wind layer is also baked no deeper
  than `windMaxTileZoom`, so the tile budget is no longer spent on tiles that are never asked for.
- A time lapse's frame and speed sliders ran past the right edge of its box when the layer's name was short:
  they took the width of the layer's opacity slider, which grows as the name shortens. They now share one
  column that fits the box, as wide as the opacity slider when there is room. In a narrow pane the slider
  gives way first, and then the frame's label wraps rather than running over it: a date and time only before
  its T, as the date over the time.

## [0.7.0] - 2026-12-14

### Added

- `discover.search`, `stac.search` with no catalog and `stac.find_collections` show a status bar while they
  run: which sources are still working, how many STAC catalogs' lists are read and which are being read,
  which collections are being searched and how many scenes are in. `verbose=None` (the default) shows it in a
  notebook only, `True` everywhere, `False` never; library calls outside a notebook stay quiet.
- `workers=` on the same three caps the requests made at once, for hosts that limit how fast they may be
  asked: the STAC catalogs whose lists are read together (`discover.search`, default 12), the catalogs read
  and collections searched together (`stac.search`, default 16), the catalogs asked together
  (`find_collections`, default all).
- `georest.esri.portal.getOwningPortal(service_or_hit)` gives the portal a found service belongs to (its
  federated ArcGIS Enterprise portal, or its ArcGIS Online organization's `https://<org>.maps.arcgis.com`),
  to search the rest of what that organization publishes with `searchPortal(portal=url)`.
- Raster layer colors take transparency: a `palette` or `classLegendDict` color may be 8-digit
  (`"ff000080"`) or 4-digit (`"f008"`) hex, its last two digits (or one) the alpha. A palette
  blends alpha along its ramp as it does color, so `"ffffff00,d7191c"` fades in from transparent;
  the legend shows the same transparency.
- `georest.cloud.sourcecoop.search(query, bbox=...)` finds open datasets on Source Cooperative
  (source.coop), which has no STAC search API, by searching its published catalog of datasets
  by word and bounding box. The MCP server gains `source_coop_search`.
- `georest.cloud`, a provider for cloud-native catalogs (standard library plus pandas), with
  `stac`: `catalogs()` lists the STAC catalogs georest knows (Earth Search, Planetary
  Computer, USGS LandsatLook, NASA CMR-STAC) and how each one's files are read, and
  `collections(catalog, query)` lists a catalog's collections, with the forest and land
  ones first.
- `stac.search(catalog, collections, ...)` finds scenes over a bounding box or a GeoJSON
  shape (such as an EDW fire perimeter) and a date range, one row per scene, newest first.
  `df.attrs["truncated"]` says when `max_items` stopped the fetch and `df.attrs["matched"]`
  how many the server found. Paging follows both POST and GET next links, cloud cover is
  checked again here for servers that ignore the filter, and an `intersects` that is
  projected or too detailed is refused with the fix. Repeated vertices are removed, and a
  polygon that simplification collapsed to a point is dropped rather than sent (Earth Search
  rejects it).
- `stac.assets(catalog, collection, item)` lists one scene's files, `stac.footprints(scenes)`
  returns the scenes' outlines as GeoJSON, and `stac.sign(href, collection)` adds Planetary
  Computer's short-lived read token to a file link.
- The MCP server gains `stac_collections`, `stac_search` and `stac_assets`, for finding
  imagery and gridded data over a place. They return links and metadata, never pixels, and
  never a signed link. `stac_search` takes a `bbox`, or the EDW service, layer and filter of
  a fire perimeter, which it fetches and simplifies itself so no shape passes through the
  model; a filter matching no feature, or 20 or more, is refused with what to change.
- `examples/guide_fire_imagery.ipynb`, "What imagery exists over this fire?": finds the
  Sentinel-2 scenes over the 2020 Cameron Peak fire with `stac`, charts when they were taken,
  maps their footprints, and hands one image file to `rasterio` to read. `rasterio` joins the
  `examples` extra.
- COG layers: any Cloud Optimized GeoTIFF, local or remote (`https://`,
  `s3://`, `gs://`, `/vsi`), is a map layer with `Map.addLayer`,
  `addTimeLapse`, `addWindLayer` and `addWindTimeLapse`. The local view
  server draws the tiles (rio-tiler) and answers Query and Chart area from the
  file's values: a value series over a time lapse, class areas or the mean, and
  class transitions for a Sankey. Classes and colors stored in a file draw with
  their legend. Needs the new `cog` extra (`pip install "georest[cog]"`).
- COG checks: a local file that is not a COG is converted once into a cache;
  a remote one is served with a warning up to 50 MB and refused above, naming
  `georest.cog.to_cog` as the fix.
- `georest.sources`: one interface for every kind of geo data (describe,
  render, read, values at points, statistics, class transitions), which the
  map and the analysis helpers are written against; ArcGIS and other sources
  join it next.
- `georest.cog`: `COGSource`, `open_cog`, `point_values`, `zonal_stats`,
  `write_cog` (with class metadata as Earth Engine images carry it), `to_cog`,
  and `make_test_cogs`, seeded example COGs that need no download.
- The view server's `/cog` routes (tiles, points, statistics, transitions)
  serve sources registered under unguessable ids, to any origin, so maps work
  in Colab (through its port proxy) and remote Jupyter.
- `export_html` bakes COG layers' tiles beside the page, or inline with
  `inline=True`; such a page's Query and Chart area read tile colors and say so.
- `georest.cloud` grows past finding links: static and Portolan catalogs are walked behind
  `stac.collections`, `stac.search` and `stac.assets` (a broken child link is skipped with a
  warning); `stac.assets(catalog, collection)` lists a collection's own files; every file row says
  what georest opens it as (`opens_as`); `stac.catalogs(index=True)` adds STAC Index's public
  catalogs; `stac.find_collections` searches several catalogs at once, listing any that fail.
- `georest.cloud.open_asset` opens a found file as a georest source (with the `cog` extra): one
  file, or several stacked as bands (`StackSource`); Planetary Computer links are signed and
  renewed before they expire, NASA's read with `EARTHDATA_TOKEN`, public S3 files read unsigned;
  STAC class metadata becomes the legend. `georest.cloud.to_collection` makes scenes a time series,
  one mosaic per date, least cloudy first (`MosaicSource`). `Map.addLayer` and `Map.addTimeLapse`
  take search rows and DataFrames directly; three stacked assets draw as red, green and blue.
  A catalog's links are followed and opened only when they are public web or bucket links (never
  local files or internal addresses; `georest.cloud.open.ALLOW_LOCAL_FILES` opts in).
- Radar: the viz key `db` draws backscatter stored as linear power in decibels (`min` and `max` in dB);
  Query answers in dB, and Chart area averages power before converting.
- A multi-band file found with `georest.cloud` takes its band names from STAC (`eo:bands`, or STAC
  1.1 `bands`): NAIP opens as `red`, `green`, `blue` and `nir`. `to_collection` opens its files
  side by side and fetches the collection once (NAIP's 84 files over a town: 195 s to 26 s).
- `georest.weather.hrrr` and `georest.weather.windninja`, moved from geeViz without Earth Engine (`georest[hrrr]`):
  `getHRRR` writes NOAA's HRRR as one COG per hour for a region and window (byte-range downloads,
  winds rotated to true north, resampled onto WGS84, cached by name, to a folder or `gs://`) and
  returns `{valid time: file}` with a table of each hour's run and source; `getWindNinja` runs
  WindNinja per hour from HRRR's wind over USGS 3DEP elevation. File names match geeViz's, whose
  `getHRRR` / `getWindNinja` now wrap these. `examples/hrrr_examples.ipynb`.
- `georest.weather.downscale`: geeViz.weather's MicroMet terrain downscaling, run locally on HRRR
  and 3DEP with numpy and rasterio: `downscaleWind` (or `method="windninja"`), `downscaleTemperature`,
  `downscaleDewpoint` and `downscalePrecipitation`, one COG per hour, plus array forms.
  Terrain-only options: Winstral's shelter index, roughness from Esri's 10 m land cover (log wind profile),
  and sun on slopes for temperature.
- `georest.weather.gfs.getGFS`: NOAA's GFS as one COG per hour, by byte range like HRRR.
- `georest.weather.learn.trainDownscaler`: a regression or random forest that learns HRRR from GFS
  (analysis pairs), scored on held-out dates; `predict` makes HRRR-like files from GFS.
- `examples/weather_examples.ipynb` (was `hrrr_examples.ipynb`): resampling compared, every downscaling
  method with a strengths and weaknesses table, GFS beside HRRR, the learned models, other models.
- The viz key `resample` (`"nearest"` or `"near"`, the default; `"bilinear"`, wind's default; `"bicubic"` or `"cubic"`) draws a
  layer smoothly between cells, for tiles, renders and exported pages; class layers refuse it, and
  Query and Chart area still read the cells' own values. The HRRR examples use bilinear.
- `georest.palettes`: Gena's ee-palettes and the weather ramps, moved from geeViz (which
  re-exports them). The viz key `maskBelow` leaves small values undrawn (display only).
- Query charts of several bands name their lines (geoView's stylesheet hid Plotly's legend) and
  lead with the band the layer draws.
- Wind particles that reach the edge of the data end there, instead of piling up at the
  edge.
- `getWindNinja` shows the same progress bar and status as `getHRRR`; both say how to raise
  `max_hours`.
- In a notebook, `Map.view()` prints the map's URL once: its return value (still the URL) no
  longer shows it again as the cell's output.
- `services.exportImage(..., interpolation=None)` leaves the parameter to the server (3DEP's
  ImageServer answers 502 to some requests that name it).
- `stac.coverage(scenes, area, by="day")`: the share of an area each date's scenes cover, from their
  footprints; `to_collection(..., cover=area)` keeps only the dates that cover all of it and warns
  about the rest.
- COG tiles a file cannot reach are answered without opening it, so a mosaic of many files draws
  quickly.
- `write_cog` writes every band as data: a 4th byte band (near infrared) was tagged as alpha.
- `georest.sample_data.paths()`: small real clips west of Fort Collins (Impact Observatory land
  cover 2017 to 2023, monthly 2024 Sentinel-2 NDVI and July natural color, the Copernicus DEM,
  HRRR wind for the Marshall Fire), found with `georest.cloud` (sources and licenses in
  `examples/data/SOURCES.md`).
- `examples/cloud_native_examples.ipynb`: finding data in STAC and Portolan catalogs, then COG
  layers, time lapses, charts and analysis on the real clips; the test suite runs it.

- An Earth Engine vector layer can be colored by one of its properties:
  `classProperty` with `class_values`, `class_names` and `class_palette`
  lists in its viz. Each class is drawn in its color (by `style`, with
  `styleParams` for point size and width) and the layer gets a class legend
  built from the lists, with no extra Earth Engine request. Lists that do not
  line up are refused with a message naming the mismatch.

### Changed

- `pip install georest` now includes numpy, rasterio, rio-tiler, rio-cogeo, google-cloud-storage and
  scikit-learn; the `cog` and `hrrr` extras remain, empty. `georest.hrrr` and `georest.windninja` are
  `georest.weather.hrrr` and `georest.weather.windninja`.

- The wind layers' viz builders moved here from geeViz (`georest.view._wind`),
  shared by geeViz's Earth Engine wind and georest's COG wind. A unit alias
  (`units="mph"`) no longer breaks the wind legend label.

### Fixed

- A saved map bakes a time lapse tile by tile, every frame of a tile in turn, so the frames' shared Zarr
  chunks are read once while in the chunk cache. NOAA's GFS analysis over the globe (24 hours) baked in
  6.5 minutes, where it took more than 30, downloading each tile's chunks again for every frame.
- Query on an ArcGIS image service whose legend names its classes but not their values (the Forest Service's
  RAVG: six legend items for values 1 to 9) gives the class's swatch and name with the value, as a class map with
  numbered classes does: the legend swatch whose color the service draws at the clicked point, looked up once per
  value. A lookup the service does not answer within 8 seconds is cancelled and the value shown alone.
- An ArcGIS image or map service's legend is asked once per service and drawing, shared by every layer that
  draws it, and asked again when it fails. A slow `/legend` (RAVG's) timed out for one of two layers on the
  service, which then showed no legend and no class names in Query or Chart area; Query and Chart area also
  ask for the legend themselves when a layer has none.
- An image service's legend is asked with the layer's `bandIds`, so a color infrared NAIP layer's legend names
  the bands it draws (Red: Band_4, Green: Band_1, Blue: Band_2), not 1, 2 and 3.
- Saved Sankey charts (PNG, SVG, HTML) have a 32 px margin left and right, and the title starts where the
  diagram does. The SVG and HTML files show each flow's and class's hover text (as SVG titles; they carry no
  script), and the HTML page brightens the flow under the pointer.

- Clicking an hourly image collection or time lapse charted every hour on
  one date: images were labeled with the day-only default query format, so
  all six hours of an afternoon read "2026-08-07" and stacked into a
  vertical line. A time lapse's query now uses its own `dateFormat` (as
  wind time lapses already did) unless a `queryDateFormat` is set, and any
  collection whose labels collide is labeled to the minute instead.

## [0.6.3] - 2026-11-28

### Changed

- A layer's loading bar shows a sliver as soon as its tiles start loading
  (at 0% the row looked idle), pulses while tiles are still coming in, and
  holds still once every tile is in.

- geoView: double-click no longer zooms the map, so a Query click queries at
  once instead of waiting 300 ms for a possible second click. Zoom with the
  wheel, the + and - buttons or a pinch.
- Chart area settings show "Transition years" only when a layer charts as a
  Sankey.
- A Sankey's subtitle and saved image show the years it covers as one span,
  earliest start to latest end ("1985-2022"), with a "-" like the line
  charts, whether its periods are single years or ranges.
- A transition period row takes a year (the default) or a range written the
  older way ("1985-1987"). Ranges given in the url or the run script show as
  ranges instead of as their start year.
- Transition periods can mix years and ranges:
  `[[1985, 1988], 1990, 2000, [2021, 2023]]`, from the run script
  (`sankeyTransitionPeriods`) or the url. A range charts its years' most
  common class. Bare years in a mixed list used to be dropped or, in
  validation, to stop the Sankey. An ArcGIS image service Sankey takes single
  years and says so when given a range.
- Every example notebook has Colab and GitHub links, and installs georest
  when it is missing, so the Colab link runs.

### Fixed

- A long subtitle on an output card no longer squeezes its title to a word
  per line: the subtitle moves under the title.

## [0.6.2] - 2026-11-26

### Added

- Chart area on XYZ tile layers. With `canAreaChart`, geoView reads the
  layer's own tiles over the area in the browser (the tile server must allow
  CORS; one that does not gets an error naming the layer) and charts from
  their colors: area by class for a layer with a `classLegendDict`, the mean
  for a layer with a color ramp (`palette`, `min`, `max`, each color read back
  to a value along the ramp), and area by color, the twelve largest plus
  "Other", for a layer with neither. Areas are each pixel's Web Mercator
  ground area; the zoom steps down until at most 64 tiles cover the area.
- Tile time lapses: `Map.addTimeLapse` takes tile templates, a dict
  `{label: template}` or one template with `{time}` and `viz["times"]`
  (`viz["labels"]` names the frames). Chart area charts each frame's class
  areas or mean over time, and with `"sankey": True` a thematic time lapse's
  class transitions between periods. Query reads the frame shown. The map
  document has a new layer type, `xyz.timelapse`.
- `Map.addTileLayer` takes `viz` (`palette`, `min`, `max`, `canAreaChart`,
  `areaChartParams`, `legendTitle`), and `Map.addLayer` passes a tile layer's
  viz through, so a tile layer with a color ramp has a ramp legend.
- Past its `maxZoom`, a tile layer (and a tile time lapse) shows its
  `maxZoom` tiles enlarged instead of asking the server for tiles it does not
  have.
- The geoView starter notebook charts NASA GIBS tile services: MODIS land
  cover as a time lapse with class areas and a Sankey, and MODIS NDVI's
  monthly mean.

### Fixed

- `edw.search_edw_services(theme=...)` with a theme EDW does not have (the
  docstring's own `theme="recreation"`) returned no services, silently. It now
  raises `ValueError` naming the valid themes and suggesting the word as a
  query instead.

### Changed

- `Map.view()` takes `open_browser` and `open_iframe` the way geeViz's does:
  setting one opens only that one, turning one off opens the other, and both
  can be on. In a notebook, `Map.view(open_browser=True)` now opens the
  browser (it used to frame the map anyway).
- `Map.view()` says where it serves from: the viewer's folder and address,
  then the map's URL (or, for a map framed inline in a notebook, where its
  files come from).
- On phones the tab bar along the bottom (Layers, Tools, Output) is 3rem tall
  instead of 4rem.
- `wind-particles.js` moved from `static/js/vendor/` to `static/js/`. It is
  geeViz's own particle code, not a third-party file.
- The example notebooks have short titles.
- The example notebooks find their services by searching (`portal.searchPortal`,
  `edw.search_edw_services`, the USGS site search) instead of starting from
  typed-in URLs, service names and site ids.
- geoView's Query tool queries on a single click (a tap on phones) instead of
  a double-click. A double-click zooms the map and queries nothing: a click
  waits 300 ms, and a second click near it in that time makes both the
  double-click. The pin marks the point queried until the next click or until
  Query is turned off; Escape closes the query popup.
- While Query is on, pointing at a feature of a visible GeoJSON or ArcGIS
  feature layer highlights it and shows its name (a name, title or label
  field, the layer's display field, or the layer name). Hover reads only what
  is already drawn and asks no server. It is off on touch screens.
- A double-click zooms the map in geoView unless Distance, Area or Chart
  area's Draw is using it to finish a shape.

## [0.6.1] - 2026-11-25

### Fixed

- `Map.view()` in a notebook no longer prints IPython's "Consider using
  IPython.display.IFrame instead" warning under every map.

### Added

- `examples/geoview_starter.ipynb`, the geoView starter notebook: geoView
  one capability at a time, from one GeoJSON layer to time lapses charted as
  line charts and Sankeys, charts of drawn areas, and a saved web page. The other example notebooks gain
  maps and charts too: time lapses with area charts in the imagery, fire
  history and USFS examples, owner groups by county in the forest inventory
  guide, and more maps in the EDW, services, streamflow and water data
  examples.

### Changed

- The viewer's messages say geoView, not Delta (its name while it was built
  in geeViz, where it is now the "geoview" skin).
- geoView shows the georest logo (in the sidebar, the phone menu and the
  browser tab) instead of geeViz's. A map document can name a logo the
  viewer ships with `brand.logo`; geeViz names `"geeviz"` for its own maps.
- The example notebooks map with `georest.view` instead of folium, and every
  example with something to place on a map now has one: the guides to fire
  history, streamflow, imagery services and forest inventory (Oregon's FIA
  county estimates, by county), and the EDW, water data, services and USFS
  examples. The fire history guide asks EDW to simplify perimeters
  (`max_allowable_offset`) instead of thinning them in Python, which had
  collapsed every ring. The `examples` extra no longer installs folium.

## [0.6.0] - 2026-11-25

### Added

- `georest.view`: geoView, an interactive map viewer for ArcGIS, GeoJSON and
  XYZ tile layers (and Earth Engine layers, when a map carries them). It is
  geeViz's Delta viewer, moved here so it can be used without Earth Engine.
  - `from georest.view import Map` gives a map with geeViz's method names:
    `addEsriFeatureService`, `addEsriMapService`, `addEsriImageService`,
    `addLayer` (GeoJSON), `addTileLayer`, `addTimeLapse`,
    `addAreaChartLayer`, `setCenter`, `centerObject`, `turnOnInspector` and
    the rest. `Map.view()` opens it, `Map.export_html(path)` saves it as one
    page.
  - A map is a JSON document (`geoview: 1`, its layers, view and commands),
    read by the page inline or from `?doc=` on the same site.
  - `Map.view()` runs a small local server (port 8765, or `GEOVIEW_PORT`)
    whose `/proxy` sends secured ArcGIS requests with the token added on the
    server, so a token never reaches the page. It forwards only ArcGIS REST
    paths on public addresses, answers only the server's own pages, and sends
    a token only to the service it was given for. A public service that
    refuses cross-site requests is asked again through `/proxy`. Run as a
    script, the server keeps serving after the script ends, until Ctrl+C.
  - In a notebook, `Map.view()` shows a self-contained page (the map inline,
    geoView's files from jsDelivr at this release), so maps show on hosted
    notebooks and in saved output. A map with a secured layer is shown from
    the local server instead.
  - `Map.addLayer` works out what it was given: an ArcGIS service URL (feature
    layer, map service or image service, its options in `viz`), a tile URL
    with `{z}`, `{x}` and `{y}`, a GeoJSON URL (loaded by the viewer), GeoJSON
    text, or GeoJSON data. `Map.addTimeLapse` takes a time-enabled ArcGIS
    service. The specific methods still work.
  - `viz["reducer"]` on an ArcGIS image service ("first", "last", "min",
    "max", "mean", "sum", "blend") combines overlapping rasters, as an
    ArcGIS `mosaicRule` mosaic operation.
  - Query on a tile layer shows the color under the click, and the
    `classLegendDict` class nearest that color.
  - In notebooks and exported pages, the viewer's files load from a CDN; a
    Google Maps key ships by default and `Map.setMapsKey()` or
    `GOOGLE_MAPS_API_KEY` replaces it.

## [0.5.2] - 2026-11-24

### Changed

- EDW moved to `georest.usfs.edw`, beside FIA and LCMS: georest files a data
  source under the agency that publishes it, as `georest.fema.nfhl` and
  `georest.nifc.perimeters` already were. `from georest import edw` gives the new
  module. `georest.esri.edw` (and 0.4's `georest.restesri.edw`) still import that
  same module, with a `DeprecationWarning`; importing `georest.esri` alone no
  longer loads EDW.
- EDW is built on `georest.esri`. Its queries are
  `services.queryFeatureService`, `services.queryAnalytic` and
  `services.topNPerGroup` on the EDW layer, `get_layer_info` is
  `services.getLayerInfo`, and the catalog and service details come from
  `portal.getServiceMetadata`. What stays EDW's own is the catalog search with
  its themes, layer roles and the FGDC/ISO metadata. The function names,
  arguments and results are unchanged; `get_layer_info` on a group layer now
  raises `ValueError` naming its sub-layers, as `services.getLayerInfo` does,
  rather than returning an empty layer.
- An Esri error object in a 200 answer is raised as `EsriServiceError`
  (from `georest.esri`), both a `ValueError`, which `services` and `portal`
  raised, and a `RuntimeError`, which EDW raised, so either `except` keeps
  catching it.
- `services.queryFeatureServiceCount` POSTs a spatial count, since a polygon
  can be longer than a URL may be.

### Added

- `services.queryFeatureService(..., if_more=)`: `"raise"` (the default, as
  before), `"truncate"` (one request, keeping what the server returns, with the
  workaround for servers that answer a complex area with zero features) or
  `"page"` (a page of the layer's own `maxRecordCount` at a time). Also
  `in_sr` and `max_allowable_offset`. Paging and that workaround were EDW's
  alone; now any ArcGIS layer has them, FEMA's and NIFC's included.
- `services.queryAnalytic` and `services.topNPerGroup`: server-side window
  functions on any ArcGIS layer that supports `queryAnalytic`.
- `edw.service_url` and `edw.layer_url`: the full URL of an EDW service or
  layer, for any `georest.esri` call.

## [0.5.1] - 2026-11-20

### Added

- `georest.nifc.perimeters`: wildfire perimeters from the National
  Interagency Fire Center by fire name. `find_fires(name, year=...)` lists
  the matches, and `fire_perimeter(name, year=...)` returns the official
  interagency perimeter as GeoJSON with its acres and its discovery,
  containment and fire-out dates. geeViz's `fireLib.burn` builds its
  before/after windows from those dates.

## [0.5.0] - 2026-11-02

### Added

- `georest.fema`, the FEMA provider (standard library only), with `nfhl`:
  `flood_zone(lon, lat)` reads the flood zone at a point from the National Flood
  Hazard Layer, and `map_dates(lon, lat)` says when that map took effect, with any
  later Letter of Map Revision and new maps that are pending or preliminary. A failed
  query raises, or is named in `unchecked`, rather than reading as "no zone".
- `georest.fema.openfema`: disaster declarations from OpenFEMA. `declarations(...)` returns
  FEMA's rows, one per declared county, complete past the 10,000-row page limit;
  `disasters(...)` groups them one row per disaster, so rows are never counted as
  disasters (Texas since 2025: 100 rows, 16 disasters).
- `georest.noaa`, the NOAA provider: `nws` (active alerts at a point, in a state or
  nationwide, with `has_polygon` for zone-only alerts; the forecast at a point; the
  latest observations at the nearest stations, dropping stale readings), with one unit
  system per call (`units="us"` or `"si"`, the unit in the column name) since the NWS
  API itself mixes them; `nwps` (river gauges, flood categories, forecast crests and
  flood stages, `-999` sentinels as `None`); `coops` (tide stations, measured water
  levels with their datum, predictions); `nhc` (active tropical cyclones).

- `georest.usfs`, the USDA Forest Service provider, moved here from geeViz's
  `fsInsights`:
  - `fia`: FIA estimates from FIADB-API (EVALIDator) with `se_pct` and `plots` on every
    cell and thin cells flagged `unreliable`, plus local validation of attribute,
    evaluation and grouping before the request is sent; and the searches that find what
    to estimate (`fia.find_attributes`, `fia.find_evaluations`, `fia.find_groupings`).
  - `vocab`: the FIA catalogs behind those searches, cached under `~/.georest/usfs`
    (`GEOREST_USFS_CACHE` to move it) with a bundled snapshot.
  Use it like the other providers, through the module: `from georest.usfs import fia`,
  then `fia.estimate(...)`. The package itself exports only its modules and the shared
  error classes; `georest.fia` and `georest.lcms` are top-level aliases.
  - `lcms`: LCMS land cover, land use and change summaries for precomputed areas, with
    visualization parameters taken from the API.
  - `lcms_ee`: LCMS over any geometry through Earth Engine (optional, `georest[ee]`).
  - `align`: LCMS treed area beside FIA forest-land area, with the reasons they differ.
- `estimate()` accepts several evaluations (`wc=[102025, 242025]`) and estimates across
  them in one request, the only way to get a correct combined standard error.
- Warnings FIADB-API attaches to an estimate are returned in `df.attrs["warnings"]` and
  logged.
- An `ee` extra, `pip install "georest[ee]"`.
- `georest.usgs.nldi`: the USGS Hydro Network-Linked Data Index. Find the river reach at a
  point (`find_flowline`), navigate upstream or downstream (`flowlines`, and `sites_along`
  for the gages, water-quality sites, dams and other features on the way), and delineate the
  basin draining to a point (`basin`). Sites come back as DataFrames, shapes as GeoJSON.
- `georest.usgs.nationalmap`: the 3DEP elevation at a point or many (`elevation`,
  `elevations`, from the Elevation Point Query Service), and every downloadable National Map
  product covering an area (`find_products`, with `list_datasets` for the exact names): 3DEP
  elevation and lidar, US Topo, NAIP and more, each with its download link.
- `georest.usgs.earthquakes`: the USGS earthquake catalog. `search` by time, box or
  circle, magnitude, depth, event type and PAGER alert level returns every match (the
  service refuses searches over 20,000 events, so they are fetched in pages); `count` sizes a
  search first; `get_event` lists an event's products, such as ShakeMap and DYFI.
- `georest.usgs.sciencebase`: search ScienceBase, the catalog of USGS data releases
  (`search`, `count`, every page fetched unless you pass `limit`), and read an item's details
  (`get_item`), the items inside it (`children`) and its files with download links
  (`item_files`).
- `georest.usgs.wqp`: the Water Quality Portal, run by the USGS and EPA. `find_sites` and
  `get_results` search by site, state, county, box or HUC, characteristic and date, in the
  portal's WQX 3.0 format (the original format stopped receiving USGS data in 2024). Results
  are DataFrames that keep identifiers as text, so HUC and FIPS codes keep their leading
  zeros, plus `lon`, `lat`, `date`, numeric `value` and `unit`.
- An `Example::` section in the docstring of every public function, and
  `tests/test_live_docstring_examples.py`, which runs every one of them against the live
  services (behind the usual switches, plus new `FIA_LIVE`, `LCMS_LIVE` and `EE_LIVE`) and
  checks offline that each one compiles.
- Guide notebooks that each answer one question with interactive charts and maps, run before
  they are saved so their results show without running them: `guide_forest_inventory`
  (FIA estimates and their uncertainty), `guide_fire_history` (EDW and MTBS),
  `guide_imagery_services` (LCMS change from an ArcGIS image service) and
  `guide_streamflow` (USGS Water Data). `pip install "georest[examples]"` adds Plotly and
  Folium. `tests/test_example_guides.py` checks they are saved clean.

- `georest.to_frame()` (in `georest.frames`): any georest result as a DataFrame. A
  FeatureCollection (an esri query), a list of Features, or a list of records (an EDW
  service search, a portal search) becomes one row each, with `lon`/`lat` for points and
  `geometry=True` to keep the shapes. The esri docstring examples now end in it.
- `edw.query_features(max_allowable_offset=...)`: simplified geometry from the server, for
  maps (a national forest boundary drops from megabytes to kilobytes). Kept on the
  complex-area fallback that re-fetches features by id.
- `georest.mcp`, an MCP server of georest's data clients for LLM agents (`pip install
  "georest[mcp]"`, then `georest-mcp`): 18 read-only tools covering FIA estimates and
  search, LCMS summaries, USGS water data, the river network, elevation, earthquakes,
  ScienceBase, the Water Quality Portal, EDW, portal search and Feature Service queries.
  Every tool returns every row it got; API limits are parameters and are labeled when they
  bite, and earthquake searches count first and refuse more than `max_events`. Failures
  come back as `{"error": ...}` with a hint. Tools that take a URL accept only https
  addresses that resolve to public IPs. The FIA sampling-error rules ride in the server's
  instructions. Data tools only; no code execution.
- The example notebooks show DataFrames throughout. The EDW, services and waterdata
  walkthroughs gained context, a map of the fires in a national forest, an LCMS
  acres-by-class chart read from the service's own class table, a month of flow and a map of
  current discharge.

### Changed

- The provider subpackages drop their `rest` prefix: `georest.restesri` is now
  `georest.esri`, `georest.restusgs` is now `georest.usgs`, and the Forest Service clients
  are `georest.usfs`. The old names still import, as the same modules, with a
  `DeprecationWarning`, and will be removed in a later release.
- `georest.usgs` returns pandas DataFrames, like `georest.usfs`; `georest.esri` still uses
  only the standard library.
- **Breaking: `waterdata`'s helpers return DataFrames.** `search_monitoring_locations`,
  `get_time_series_metadata`, `get_daily_values`, `get_continuous_values`,
  `get_latest_values`, `get_field_measurements` and `get_peaks` return one row per feature,
  every property a column, `value` a float (NaN where a qualifier such as "Ice" stands in
  for a number), and a site's point as `lon`/`lat`. `truncated` and `rate_limit` move from
  the FeatureCollection to `df.attrs`. `get_monitoring_location` returns one flat record.
  `get_items` still returns the raw GeoJSON, and `to_rows` still flattens it. To migrate,
  drop `to_rows(...)` around a helper's result and read `df["value"]` directly.
- pandas is now a dependency, for `usfs` and `usgs`, which return DataFrames, and for
  `georest.to_frame`. `esri` still uses only the standard library, and the packaging tests
  hold it to that.
- Compared with geeViz's `fsInsights`: the transport uses `urllib` instead of `requests`;
  `find_attributes`, `find_groupings` and `find_evaluations` return every match, best
  first, instead of the first 25 (`limit=` is still accepted); long `strFilter` values are
  sent by POST; and the error base class is `USFSError`.
- FIA search ranks an attribute whose description contains the whole query above ones that
  only share its words: `fia.find_attributes("area of forest land")` now leads with
  attribute 2, "Area of forest land, in acres".

### Fixed

- `portal.searchPortal` and `portal.getServiceMetadata` docstring examples began with
  `import portal`, which cannot work after `pip install georest`, and used a made-up portal
  and placeholder service URLs. They now run as written.
- Spatial filters given a GeoJSON geometry were rejected or wrong. `geometryType` stayed
  `esriGeometryEnvelope` whatever the geometry, so a GeoJSON polygon (converted to Esri
  `rings`) was sent labelled an envelope and ArcGIS answered HTTP 400. The type now follows
  the converted geometry in `services` (`queryFeatureServiceCount`, `queryFeatureService`,
  `computeStatisticsHistograms`) and `edw` (`query_features`, `query_features_analytic`,
  `query_features_with_pagination`, `_query_object_ids`); an explicit non-default type is
  kept.
- GeoJSON polygons are now wound the way Esri reads them: exterior rings clockwise, holes
  counter-clockwise (RFC 7946 is the reverse). Copied as-is, a polygon with a hole sent the
  hole as a second exterior, so the filter covered the area meant to be excluded.
  `LineString`/`MultiLineString` and `MultiPoint` now convert to `paths`/`points`. The
  two copies of `_convert_geometry` (`services`, `edw`) share one implementation in
  `_geojson`.

## [0.4.0] - 2026-10-04

### Added

- `georest.restesri.auth`: sign in to ArcGIS Online or an Enterprise portal as a user.
  `auth.login(...)` runs an OAuth 2.0 authorization code + PKCE flow in the browser, so
  enterprise SSO (SAML/eAuth) works; `auth.set_token(...)` accepts a token from elsewhere,
  such as `GIS("Pro")` in the arcgis API, with optional `referer=` and `refresh=`. Calls
  in `portal` and `services` made without `token=` use the session, but only on hosts it
  covers (the portal, `*.arcgis.com` for AGOL, federated servers, `auth.trust_host`).
  Tokens are refreshed before expiry and once after a 498. `persist=True` saves the
  refresh token to `~/.georest/esri_credentials.json`, restored automatically on the first
  request.
- `georest-login` command for signing in from a terminal (`--status`, `--logout`), the
  intended route for MCP servers.

### Changed

- `token=""` on restesri calls now forces an anonymous request; `token=None` (the
  default) defers to the signed-in session. Previously both meant anonymous.
- restesri `_http` error messages replace any `token` query value with `REDACTED`.
- Esri errors with code 498 or 499 now include a hint to sign in with `georest-login`.
- The Esri JSON -> GeoJSON converters live in one private module,
  `restesri/_geojson.py`, shared by `services` and `edw` (which re-exports
  them under the same names). Two copies is how the fallback drifted.

### Fixed

- `restesri.services.queryFeatureService`: on its `f=json` fallback (taken
  whenever the `f=geojson` request fails, including a transient network
  error) polygons are now split by ring winding, so a multipart polygon comes
  back as a `MultiPolygon` and holes stay holes. It used to hand Esri's flat
  ring list to one GeoJSON Polygon, turning every part after the first into a
  hole in the first. Feature ids on that path now come from the object-id
  attribute (`OBJECTID`, `FID` ...) instead of the feature's position, and a
  server-supplied id is never overwritten - the same rules `edw` already
  followed.

## [0.3.0] - 2026-09-23

### Added

- `georest.restusgs`, a second provider subpackage, with `restusgs.waterdata`: a client
  for the USGS Water Data OGC API (`https://api.waterdata.usgs.gov/ogcapi/v1`), the
  modern replacement for the legacy NWIS Water Services. `list_collections`,
  `get_queryables`, `get_items` (any collection), `search_monitoring_locations`,
  `get_monitoring_location`, `get_time_series_metadata`, `get_daily_values`,
  `get_continuous_values`, `get_latest_values`, `get_field_measurements`, `get_peaks`,
  and `to_rows` to flatten a FeatureCollection into plain dicts. Results are GeoJSON
  `FeatureCollection` dicts like the rest of georest; the time-series functions sort by
  `(time_series_id, time)` client-side because the API does not sort.
- Every fetch is bounded by `max_items` (default 10 000; `None` for unlimited) and the
  result carries `truncated: True` when the server had more. Results also carry
  `rate_limit: {"limit", "remaining"}` when the API reports the caller's budget.
- API-key support: `USGS_API_KEY` (or `USGS_WATERDATA_API_KEY`) in the environment,
  `waterdata.set_api_key(...)`, or a per-call `api_key=`. The key is sent only as the
  `X-Api-Key` header. Anonymous use still works. A 429 the client won't wait out raises
  `waterdata.RateLimitError` (a `RuntimeError` subclass) with `.retry_after`.
- `restusgs` has its own private transport, `restusgs._http`, which adds to the restesri
  one: `headers=` on every fetcher, `fetch_json_with_headers`, `post_json_body`, the first
  400 characters of an HTTP error body in `RuntimeError` messages, and a short retry on
  502/503/504 (1 s, 2 s) and on 429 when `Retry-After` is at most 5 s.
- Top-level lazy re-exports `georest.restusgs` and `georest.waterdata`.
- `USGS_LIVE=1` gates the new live tests; `tests/support.py` gains `patched_module`,
  `patched_ogc`, `FakeOgcServer` and `observation`.

### Changed

- `docs/api.md` is now the reference for the whole package rather than `restesri` alone,
  and gains a "Using georest from an MCP server" section.
- `tests.support.RecordingFetch` accepts and records a `headers=` keyword.

## [0.2.0] - 2026-09-14

### Added

- `portal.searchPortal(..., org_scoped=None)`. An ArcGIS Online organization URL
  (`https://<org>.maps.arcgis.com`) searches all of ArcGIS Online unless the query
  names the organization, so searching a city's portal for "evacuation" returned
  other states' layers first. `org_scoped` restricts results to the portal's own
  organization: `None` (default) scopes organization URLs automatically when `raw_q`
  isn't given, `True` always scopes, `False` never does.

### Changed

- **BREAKING:** `searchPortal` on an ArcGIS Online organization URL now returns only
  that organization's items. This includes the built-in `portal="nasa"`. Pass
  `org_scoped=False` for the 0.1.0 results.
- **BREAKING:** passing `q`, `num` or `f` through `searchPortal`'s `**filters` now
  raises `TypeError`. In 0.1.0, `q` silently replaced the assembled query (dropping
  `query` and `data_only`), and `f`/`num` overrode the response format and bypassed the
  100-result cap. Use `raw_q` and `limit` instead.
- Scoped searches make one extra `/sharing/rest/portals/self` request per portal and
  token, cached for the life of the process. If the organization id can't be
  resolved, `searchPortal` raises `RuntimeError` rather than silently searching all
  of ArcGIS Online.
- When scoping, parentheses and quotes that would break the `orgid:` clause are
  removed from a free-text `query`, which is searched as plain words. A `raw_q` that
  would break it raises `ValueError`.

## [0.1.0] - 2026-09-10

First release as an installable distribution. Previously this was a loose
`RESTesri/` directory that imported only because the repository root happened to be
on `sys.path`.

### Changed

- **BREAKING:** `RESTesri` is no longer a top-level package. It is now
  `georest.restesri`, a subpackage of the new `georest` distribution - lowercase,
  because a mixed-case import name resolves on Windows and macOS but fails on Linux.

  ```python
  from RESTesri import edw                  # before
  from georest.restesri import edw          # after - or: from georest import edw
  ```

  There is no compatibility shim: the package was never published, so every user
  installed it by cloning, and a top-level `RESTesri` module inside the wheel would
  squat a global import name.

- The `User-Agent` sent on every outbound request is now `georest/<version>` rather
  than `hostedServiceTools/1.0`, a name left over from a predecessor project.

- `VALID_THEMES` and `theme_drift()` moved from `tests/support.py` into
  `georest.restesri.edw`, so the shipped CLI no longer imports the test suite.
  `tests.support` re-exports both, so existing test imports still work.

- The theme-drift checker moved out of `tests/` and is now installed as the
  `georest-check-themes` console script.

- `refresh_fixtures.py` moved to `tools/`; it writes into `tests/fixtures/` and is
  deliberately repo-only, not an entry point.

### Added

- `pyproject.toml` (hatchling), `__version__`, PEP 561 `py.typed` marker, and an
  Apache-2.0 declaration via PEP 639.
- Lazy top-level re-exports (PEP 562): `from georest import edw, portal, services`.
- `tests/test_packaging.py`, which enforces the re-export identity
  (`georest.edw is georest.restesri.edw`) and the zero-runtime-dependency guarantee.
- CI: offline test matrix, a weekly live/drift run, and PyPI publishing via Trusted
  Publishing.

### Removed

- `scratch/` - both generator scripts hardcoded paths into a temporary directory
  that no longer exists, so neither could run; `georest-check-themes --emit`
  supersedes them.
- `esriToolsTest.ipynb` - a scratch notebook importing `arcgis.gis`, contrary to the
  stdlib-only design.
- All five `sys.path.insert(...)` bootstraps (two CLIs, three notebooks), made
  unnecessary by the `src/` layout plus an editable install.

[Unreleased]: https://github.com/redcastle-resources/georest/compare/v0.7.1...HEAD
[0.7.1]: https://github.com/redcastle-resources/georest/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/redcastle-resources/georest/compare/v0.6.3...v0.7.0
[0.6.3]: https://github.com/redcastle-resources/georest/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/redcastle-resources/georest/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/redcastle-resources/georest/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/redcastle-resources/georest/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/redcastle-resources/georest/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/redcastle-resources/georest/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/redcastle-resources/georest/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/redcastle-resources/georest/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/redcastle-resources/georest/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/redcastle-resources/georest/releases/tag/v0.1.0
