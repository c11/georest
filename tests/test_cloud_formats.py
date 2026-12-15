import pytest

from georest.cloud._formats import opens_as

from .test_cloud_static import fixture

COG = "image/tiff; application=geotiff; profile=cloud-optimized"


@pytest.mark.parametrize("asset, expected", [
    ({"href": "x.tif", "type": COG}, "cog"),
    ({"href": "x.tif", "type": "image/tiff; application=geotiff"}, "raster"),
    ({"href": "x.tif"}, "raster"),
    ({"href": "x.TIF?sig=1"}, "raster"),
    ({"href": "x.jp2", "type": "image/jp2"}, "raster"),
    ({"href": "s3://b/x.zarr", "type": "application/vnd+zarr"}, "zarr"),
    ({"href": "https://h/x.zarr/"}, "zarr"),
    ({"href": "x.parquet", "type": "application/vnd.apache.parquet"}, "geoparquet"),
    ({"href": "x.geoparquet"}, "geoparquet"),
    ({"href": "x.fgb", "type": "application/vnd.flatgeobuf"}, "flatgeobuf"),
    ({"href": "x.pmtiles", "type": "application/vnd.pmtiles"}, "pmtiles-vector"),
    ({"href": "x.pmtiles", "type": "application/vnd.pmtiles", "pmtiles:tile_type": "png"}, "pmtiles-raster"),
    ({"href": "x.pmtiles", "roles": ["data", "raster"]}, "pmtiles-raster"),
    ({"href": "x.copc.laz", "type": "application/vnd.laszip+copc"}, "copc"),
    ({"href": "x.copc.laz"}, "copc"),
    ({"href": "x.geojson", "type": "application/geo+json"}, "vector"),
    ({"href": "x.gpkg", "type": "application/geopackage+sqlite3"}, "vector"),
    ({"href": "x.zip", "type": "application/x-shapefile"}, "vector"),
    ({"href": "x.kml"}, "vector"),
    ({"href": "x.webp", "type": "image/webp", "roles": ["thumbnail"]}, None),
    ({"href": "meta.xml", "type": "application/xml", "roles": ["metadata"]}, None),
    ({"href": "info.json", "type": "application/json"}, None),
    ({"href": "style.json", "type": "application/vnd.mapbox.style+json"}, None),
])
def test_opens_as_by_media_type_then_extension(asset, expected):
    assert opens_as(asset) == expected


def test_sentinel_2_jp2_assets_are_rasters_not_cogs():
    item = fixture("es_search_s2_page1")["features"][0]
    assert opens_as(item["assets"]["red"]) == "cog"
    assert opens_as(item["assets"]["red-jp2"]) == "raster"
    assert opens_as(item["assets"]["visual"]) == "cog"
    assert opens_as(item["assets"]["thumbnail"]) is None
