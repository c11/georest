# georest examples

Every notebook runs as is after `pip install "georest[examples]"`, or in Colab from the badge at its top. Each one
finds its data with a search, then charts and maps what it found. Each covers its own topic completely, so a topic
can show up again in another notebook.

## Start here, in order

| Notebook | What it covers |
|---|---|
| [01_discover](01_discover.ipynb) | Every way georest finds data: ArcGIS portals, the Forest Service's data warehouse, STAC catalogs, NASA GIBS and other map services, ScienceBase, USGS water data. Each find is charted and mapped. |
| [02_view](02_view.ipynb) | Every option of the map, `georest.view`: layers of every kind, styling, legends, time lapses, Query, charts of areas over time, select layers, saving a map as a page. |
| [03_formats](03_formats.ipynb) | Every format georest reads: COGs, Zarr, NetCDF and HDF5, GeoParquet, FlatGeobuf and other vector files, PMTiles and MBTiles, tile services, lidar, STAC assets, files in cloud buckets. |
| [04_lidar](04_lidar.ipynb) | Lidar: finding it, gridding it, tree tops and crowns, the bare earth, and lidar beside other layers. |
| [05_cloud_storage](05_cloud_storage.ipynb) | From your machine to the cloud and back: local results written to buckets as cloud-optimized files, then read in place. |
| [06_reports](06_reports.ipynb) | A shareable report from a notebook: its charts, maps and tables on one page. |

## By source

| Notebook | What it covers |
|---|---|
| [usfs_fia](usfs_fia.ipynb) | Forest Inventory and Analysis estimates, with their sampling error: area, volume, carbon, growth and mortality, by state, county or a circle around a point, over the years, and on the map. |
| [usfs_lcms](usfs_lcms.ipynb) | The Landscape Change Monitoring System: land cover, land use and change, year by year, charted and mapped, and how to read it beside FIA. |
| [usfs_edw](usfs_edw.ipynb) | The Forest Service's Enterprise Data Warehouse: forests, fires, roads and more, searched, queried and mapped. |
| [usgs_water](usgs_water.ipynb) | USGS water data (streamflow and every collection of the Water Data API) and USGS's other services. |
| [esri_services](esri_services.ipynb) | ArcGIS image, feature, map and tile services: values, statistics, raster functions, time, legends. |
| [noaa_weather](noaa_weather.ipynb) | Weather for any area: HRRR, GFS, terrain-scale wind, downscaling and learned models. |
| [noaa_ocean_temperature](noaa_ocean_temperature.ipynb) | Sea surface temperature: a marine heatwave around Florida in 2023, against a normal summer. |

## Questions, answered start to finish

| Notebook | The question |
|---|---|
| [guide_fire_imagery](guide_fire_imagery.ipynb) | What imagery exists over a fire, and what does it show? |
| [guide_radar](guide_radar.ipynb) | How much land did the Black River flood in April 2025? |
| [guide_snow_cover](guide_snow_cover.ipynb) | How much longer did Yosemite's snow last in the record winter of 2023? |
| [guide_forest_structure](guide_forest_structure.ipynb) | How well does TreeMap's stand height match lidar? |

Maps, files and pictures the notebooks write go to `outputs/` beside them, which git ignores.
