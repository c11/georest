# Example data sources

Real data, clipped to [-105.2, 40.56, -105.06, 40.68] (west of Fort Collins, Colorado) in EPSG:5070, except wind (the Front Range, [-105.8, 39.6, -104.8, 40.4], on HRRR's 3 km grid). Written by `scripts/make_example_data.py`; found with `georest.cloud.stac`, and HRRR, which no STAC catalog lists that far back, with `georest.directory`.

## Landcover

License: Impact Observatory, Microsoft and Esri, 10m Annual Land Use Land Cover (9-class) V2: CC BY 4.0.

| File | Catalog | Collection | Items | Date | Note |
|---|---|---|---|---|---|
| landcover_2023.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2023 | 2023-01-01T00:00:00.000000Z |  |
| landcover_2022.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2022 | 2022-01-01T00:00:00.000000Z |  |
| landcover_2021.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2021 | 2021-01-01T00:00:00.000000Z |  |
| landcover_2020.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2020 | 2020-01-01T00:00:00.000000Z |  |
| landcover_2019.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2019 | 2019-01-01T00:00:00.000000Z |  |
| landcover_2018.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2018 | 2018-01-01T00:00:00.000000Z |  |
| landcover_2017.tif | Planetary Computer | io-lulc-annual-v02 | 13T-2017 | 2017-01-01T00:00:00.000000Z |  |

## Ndvi

License: Contains modified Copernicus Sentinel data 2024 (Copernicus Sentinel data terms). NDVI is (nir - red) / (nir + red) of the stored values; Earth Search's metadata gives an offset of -0.1, but these files hold no +1000 offset (clear water reads about 300 in red), so none is applied. Cloud, cloud shadow, cirrus, saturated and no-data pixels (the scene classification) are no data.

| File | Catalog | Collection | Items | Date | Note |
|---|---|---|---|---|---|
| ndvi_2024_01.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20240131_0_L2A (3.9% cloud), S2B_13TDF_20240131_0_L2A (0.0% cloud) | 2024-01-31 | 100% of pixels valid |
| ndvi_2024_02.tif | Earth Search | sentinel-2-l2a | S2A_13TDE_20240225_0_L2A (0.9% cloud), S2A_13TDF_20240225_0_L2A (0.0% cloud) | 2024-02-25 | 100% of pixels valid |
| ndvi_2024_03.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20240301_0_L2A (1.4% cloud), S2B_13TDF_20240301_0_L2A (3.4% cloud) | 2024-03-01 | 100% of pixels valid |
| ndvi_2024_04.tif | Earth Search | sentinel-2-l2a | S2A_13TDE_20240405_0_L2A (12.0% cloud), S2A_13TDF_20240405_0_L2A (17.5% cloud) | 2024-04-05 | 87% of pixels valid |
| ndvi_2024_05.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20240530_1_L2A (1.1% cloud), S2B_13TDF_20240530_0_L2A (0.3% cloud) | 2024-05-30 | 100% of pixels valid |
| ndvi_2024_06.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20240629_0_L2A (20.6% cloud), S2B_13TDF_20240629_0_L2A (3.3% cloud) | 2024-06-29 | 78% of pixels valid |
| ndvi_2024_07.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20240729_0_L2A (0.1% cloud), S2B_13TDF_20240729_0_L2A (0.4% cloud) | 2024-07-29 | 100% of pixels valid |
| ndvi_2024_08.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20240828_0_L2A (0.7% cloud), S2B_13TDF_20240828_0_L2A (0.0% cloud) | 2024-08-28 | 100% of pixels valid |
| ndvi_2024_09.tif | Earth Search | sentinel-2-l2a | S2A_13TDE_20240912_0_L2A (8.9% cloud), S2A_13TDF_20240912_1_L2A (9.2% cloud) | 2024-09-12 | 99% of pixels valid |
| ndvi_2024_10.tif | Earth Search | sentinel-2-l2a | S2A_13TDE_20241002_0_L2A (0.0% cloud), S2A_13TDF_20241002_0_L2A (0.0% cloud) | 2024-10-02 | 100% of pixels valid |
| ndvi_2024_11.tif | Earth Search | sentinel-2-l2a | S2A_13TDE_20241111_0_L2A (0.1% cloud), S2A_13TDF_20241111_0_L2A (0.0% cloud) | 2024-11-11 | 100% of pixels valid |
| ndvi_2024_12.tif | Earth Search | sentinel-2-l2a | S2B_13TDE_20241206_0_L2A (0.0% cloud), S2B_13TDF_20241206_0_L2A (0.0% cloud) | 2024-12-06 | 100% of pixels valid |

## True color

License: Contains modified Copernicus Sentinel data 2024 (Copernicus Sentinel data terms).

| File | Catalog | Collection | Items | Date | Note |
|---|---|---|---|---|---|
| true_color_2024_07.tif | Earth Search | sentinel-2-l2a (visual) | S2B_13TDE_20240729_0_L2A (0.1% cloud), S2B_13TDF_20240729_0_L2A (0.4% cloud) | 2024-07-29 |  |

## Elevation

License: Copernicus DEM GLO-30, produced using Copernicus WorldDEM-30 (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA; all rights reserved (free use under the Copernicus DEM licence).

| File | Catalog | Collection | Items | Date | Note |
|---|---|---|---|---|---|
| elevation.tif | Earth Search | cop-dem-glo-30 | Copernicus_DSM_COG_10_N40_00_W106_00_DEM |  |  |

## Wind

License: NOAA High-Resolution Rapid Refresh (HRRR), public domain (NOAA's open data bucket).

| File | Catalog | Collection | Items | Date | Note |
|---|---|---|---|---|---|
| wind_2021-12-30T18.tif | georest.directory (noaa-hrrr) | hrrr | https://storage.googleapis.com/high-resolution-rapid-refresh/hrrr.20211230/conus/hrrr.t18z.wrfsfcf00.grib2 | 2021-12-30T18 |  |
| wind_2021-12-30T19.tif | georest.directory (noaa-hrrr) | hrrr | https://storage.googleapis.com/high-resolution-rapid-refresh/hrrr.20211230/conus/hrrr.t19z.wrfsfcf00.grib2 | 2021-12-30T19 |  |
| wind_2021-12-30T20.tif | georest.directory (noaa-hrrr) | hrrr | https://storage.googleapis.com/high-resolution-rapid-refresh/hrrr.20211230/conus/hrrr.t20z.wrfsfcf00.grib2 | 2021-12-30T20 |  |
| wind_2021-12-30T21.tif | georest.directory (noaa-hrrr) | hrrr | https://storage.googleapis.com/high-resolution-rapid-refresh/hrrr.20211230/conus/hrrr.t21z.wrfsfcf00.grib2 | 2021-12-30T21 |  |
| wind_2021-12-30T22.tif | georest.directory (noaa-hrrr) | hrrr | https://storage.googleapis.com/high-resolution-rapid-refresh/hrrr.20211230/conus/hrrr.t22z.wrfsfcf00.grib2 | 2021-12-30T22 |  |
| wind_2021-12-30T23.tif | georest.directory (noaa-hrrr) | hrrr | https://storage.googleapis.com/high-resolution-rapid-refresh/hrrr.20211230/conus/hrrr.t23z.wrfsfcf00.grib2 | 2021-12-30T23 |  |
