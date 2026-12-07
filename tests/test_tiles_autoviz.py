"""autoViz for tile layers: georest.tiles reads the colors a tile service
publishes (NASA GIBS colormaps through WMTS capabilities, ArcGIS tile cache
legends) and fills in the viz keys the map uses for its legend, Query and
Chart area. Recorded metadata (seen live 2026-12-07) stands in for the
services."""
import json
import pathlib
import warnings

import pytest

from georest import tiles
from georest.view import mapper

FIX = pathlib.Path(__file__).parent / "fixtures" / "tiles"
GIBS = "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
NDVI = GIBS + "MODIS_Terra_L3_NDVI_Monthly/default/{time}/GoogleMapsCompatible_Level7/{z}/{y}/{x}.png"
IGBP = (GIBS + "MODIS_Combined_L3_IGBP_Land_Cover_Type_Annual/default/2020-01-01/GoogleMapsCompatible_Level8/"
        "{z}/{y}/{x}.png")
CHICAGO = ("https://tiles.arcgis.com/tiles/YiULsZbgRKmBtdZN/arcgis/rest/services/ChicagoRegional_LandCover/"
           "MapServer/tile/{z}/{y}/{x}")
TITLE_IGBP = "Land Cover Type (L3, IGBP, Annual, MODIS, Aqua+Terra)"
OSM = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

RECORDED = {
    GIBS + "1.0.0/WMTSCapabilities.xml": "gibs_epsg3857_capabilities.xml",
    "https://gibs.earthdata.nasa.gov/colormaps/v1.3/MODIS_L3_NDVI.xml": "MODIS_L3_NDVI.xml",
    "https://gibs.earthdata.nasa.gov/colormaps/v1.3/MODIS_IGBP_Land_Cover_Type.xml": "MODIS_IGBP_Land_Cover_Type.xml",
    CHICAGO.split("/tile/")[0] + "?f=json": "chicago_mapserver.json",
    CHICAGO.split("/tile/")[0] + "/legend?f=json": "chicago_legend.json",
}


@pytest.fixture
def services(monkeypatch, tmp_path):
    asked = []

    def fetch(url):
        asked.append(url)
        if url not in RECORDED:
            raise tiles.CloudError(f"Request failed (404): {url}", status=404)
        return (FIX / RECORDED[url]).read_bytes()

    monkeypatch.setattr(tiles, "_fetch", fetch)
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path))
    tiles.clear_cache()
    return asked


# ---- GIBS

def test_a_gibs_ramp_becomes_palette_min_max_and_exact_values(services):
    viz = tiles.describe(NDVI)
    assert viz["min"] == 0 and viz["max"] == 1
    assert len(viz["palette"]) == 140 and viz["palette"][0] == "f1ecec" and viz["palette"][-1] == "001801"
    assert ["f1ecec", 0.0001, 0.0051] in viz["colorValues"]
    assert ["001801", 0.9901, 1.0001] in viz["colorValues"]
    assert ["001a69", None] in viz["colorValues"]  # no data
    assert viz["maxZoom"] == 7
    assert viz["name"] == "Vegetation Index (L3, Monthly, MODIS, Terra)"
    assert "classLegendDict" not in viz


def test_a_gibs_classification_becomes_the_whole_legend(services):
    viz = tiles.describe(IGBP)
    legend = viz["classLegendDict"]
    assert len(legend) == 18
    assert legend["Evergreen Needleleaf Forests"] == "218a21"
    assert legend["Water Bodies"] == "86cae3" and legend["Unclassified"] == "646464"
    assert viz["maxZoom"] == 8
    assert "palette" not in viz


def test_gibs_times_come_from_the_capabilities(services):
    times = tiles.describe(NDVI)["times"]
    assert times[0] == "2000-03-01" and times[-1] == "2026-10-01"
    assert "2025-04-01" not in times  # the gap between the two intervals
    assert len(times) == 301 + 18  # March 2000 to March 2025, May 2025 to October 2026


def test_a_gibs_layer_by_name(services):
    template, viz = tiles.gibs("MODIS_Terra_L3_NDVI_Monthly", start="2024-01-01", end="2024-12-31")
    assert template == NDVI
    assert viz["times"] == [f"2024-{m:02d}-01" for m in range(1, 13)]
    assert viz["min"] == 0 and viz["max"] == 1
    with pytest.raises(ValueError, match="MODIS_Terra_L3_NDVI_Monthlx"):
        tiles.gibs("MODIS_Terra_L3_NDVI_Monthlx")


def test_metadata_is_read_once(services):
    tiles.describe(NDVI)
    tiles.describe(NDVI)
    assert services.count(GIBS + "1.0.0/WMTSCapabilities.xml") == 1


# ---- ArcGIS

def test_an_arcgis_tile_cache_legend_and_its_deepest_level(services):
    viz = tiles.describe(CHICAGO)
    legend = viz["classLegendDict"]
    assert list(legend) == ["Tree Canopy", "Grass/Shrub", "Bare Soil", "Water", "Buildings", "Roads/Railroads",
                            "Other Paved Surfaces"]
    assert all(len(c) == 6 for c in legend.values())
    assert len(set(legend.values())) == 7
    assert viz["maxZoom"] == 16  # maxLOD, not the 19 levels the tiling scheme lists
    assert viz["name"] == "ChicagoRegional_LandCover"


# ---- merging, plain services, failures

def test_what_the_user_gives_wins(services):
    viz = tiles.autoviz(NDVI, {"autoViz": True, "min": 0.2, "palette": ["000000", "ffffff"]})
    assert viz["min"] == 0.2 and viz["palette"] == ["000000", "ffffff"] and viz["max"] == 1
    assert "autoViz" not in viz


def test_a_service_with_no_colors_says_so(services):
    with pytest.warns(UserWarning, match="publishes no colors"):
        viz = tiles.autoviz(OSM, {"autoViz": True})
    assert viz == {}


def test_unreadable_metadata_raises_unless_the_viz_is_given(services):
    url = GIBS + "Not_A_Layer/default/2020-01-01/GoogleMapsCompatible_Level8/{z}/{y}/{x}.png"
    with pytest.raises(ValueError, match="Not_A_Layer"):
        tiles.autoviz(url, {"autoViz": True})
    with pytest.warns(UserWarning, match="Not_A_Layer"):
        viz = tiles.autoviz(url, {"autoViz": True, "classLegendDict": {"a": "ff0000"}})
    assert viz == {"classLegendDict": {"a": "ff0000"}}


# ---- on the map

def test_add_layer_with_autoviz_fills_the_tile_layer(services):
    m = mapper()
    m.addLayer(IGBP, {"autoViz": True, "canAreaChart": True})
    layer = _last_layer(m)
    assert layer["viz"]["classLegendDict"]["Water Bodies"] == "86cae3"
    assert layer["source"]["maxZoom"] == 8
    assert layer["name"] == TITLE_IGBP
    assert "autoViz" not in layer["viz"]


def test_a_time_lapse_with_autoviz(services):
    m = mapper()
    template, viz = tiles.gibs("MODIS_Terra_L3_NDVI_Monthly", start="2024-01-01", end="2024-03-31")
    m.addTimeLapse(template, {**viz, "canAreaChart": True})
    layer = _last_layer(m)
    assert [f["label"] for f in layer["source"]["frames"]] == ["2024-01-01", "2024-02-01", "2024-03-01"]
    assert layer["source"]["maxZoom"] == 7 and layer["viz"]["min"] == 0


def test_add_tile_layer_takes_autoviz_too(services):
    m = mapper()
    m.addTileLayer(CHICAGO, viz={"autoViz": True})
    layer = _last_layer(m)
    assert layer["source"]["maxZoom"] == 16 and len(layer["viz"]["classLegendDict"]) == 7


def _last_layer(m):
    return m._doc["layers"][-1]
