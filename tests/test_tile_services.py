"""OGC map services on the map: WMS (a GetMap per map tile, through a tile
template with {bbox-epsg-3857}), WMTS by KVP, and OGC API Tiles (a tileset
becomes its XYZ template). georest.tiles reads each service's description;
recorded documents stand in for the services."""
import pathlib
import urllib.parse

import pytest

from georest import tiles
from georest.view import mapper
from georest.view._inputs import classify

FIX = pathlib.Path(__file__).parent / "fixtures" / "tiles"

WMS = "https://maps.example.com/geoserver/wms"
WMS_CAPS = WMS + "?SERVICE=WMS&REQUEST=GetCapabilities"
WMS_130 = b"""<?xml version="1.0"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Fires</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/jpeg</Format><Format>image/png</Format>
        <DCPType><HTTP><Get><OnlineResource xlink:href="https://maps.example.com/geoserver/ows?map=fires&amp;"/></Get></HTTP></DCPType>
      </GetMap>
    </Request>
    <Layer><Title>Root</Title><CRS>EPSG:4326</CRS><CRS>EPSG:3857</CRS>
      <Layer queryable="1"><Name>fires</Name><Title>Active fires</Title>
        <Style><Name>default</Name><LegendURL><Format>image/png</Format>
          <OnlineResource xlink:href="https://maps.example.com/legend.png"/></LegendURL></Style>
      </Layer>
      <Layer><Name>perimeters</Name><Title>Perimeters</Title></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>"""

WMS_OLD = "https://old.example.com/cgi-bin/mapserv?map=/maps/a.map&SERVICE=WMS&REQUEST=GetCapabilities"
WMS_111 = b"""<?xml version="1.0"?>
<WMT_MS_Capabilities version="1.1.1">
  <Capability>
    <Request><GetMap><Format>image/png</Format>
      <DCPType><HTTP><Get><OnlineResource xmlns:xlink="http://www.w3.org/1999/xlink"
        xlink:href="https://old.example.com/cgi-bin/mapserv?map=/maps/a.map&amp;"/></Get></HTTP></DCPType>
    </GetMap></Request>
    <Layer><Title>Root</Title><SRS>EPSG:4326</SRS><SRS>EPSG:900913</SRS>
      <Layer><Name>roads</Name><Title>Roads</Title></Layer>
    </Layer>
  </Capability>
</WMT_MS_Capabilities>"""

WMTS = "https://wmts.example.com/service"
WMTS_CAPS = WMTS + "?SERVICE=WMTS&REQUEST=GetCapabilities"
IGBP_COLORMAP = "https://gibs.earthdata.nasa.gov/colormaps/v1.3/MODIS_IGBP_Land_Cover_Type.xml"


def _matrices(ident, prefix, levels=4):
    rows = []
    for z in range(levels):
        rows.append(f"""<TileMatrix><ows:Identifier>{prefix}{z}</ows:Identifier>
          <ScaleDenominator>{559082264.0287178 / 2 ** z}</ScaleDenominator>
          <TopLeftCorner>-20037508.3427892 20037508.3427892</TopLeftCorner>
          <TileWidth>256</TileWidth><TileHeight>256</TileHeight>
          <MatrixWidth>{2 ** z}</MatrixWidth><MatrixHeight>{2 ** z}</MatrixHeight></TileMatrix>""")
    return (f"<TileMatrixSet><ows:Identifier>{ident}</ows:Identifier>"
            f"<ows:SupportedCRS>urn:ogc:def:crs:EPSG::3857</ows:SupportedCRS>{''.join(rows)}</TileMatrixSet>")


def _wmts_caps(prefix="", resource=""):
    return f"""<?xml version="1.0"?>
<Capabilities xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1"
  xmlns:xlink="http://www.w3.org/1999/xlink" version="1.0.0">
  <ows:OperationsMetadata>
    <ows:Operation name="GetTile"><ows:DCP><ows:HTTP>
      <ows:Get xlink:href="{WMTS}?"><ows:Constraint name="GetEncoding"><ows:AllowedValues>
        <ows:Value>KVP</ows:Value></ows:AllowedValues></ows:Constraint></ows:Get>
    </ows:HTTP></ows:DCP></ows:Operation>
  </ows:OperationsMetadata>
  <Contents>
    <Layer>
      <ows:Title>Land cover</ows:Title><ows:Identifier>landcover</ows:Identifier>
      <ows:Metadata xlink:type="simple" xlink:role="http://earthdata.nasa.gov/gibs/metadata-type/colormap/1.3"
        xlink:href="{IGBP_COLORMAP}"/>
      <Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>EPSG:4326</TileMatrixSet></TileMatrixSetLink>
      <TileMatrixSetLink><TileMatrixSet>WebMercator</TileMatrixSet></TileMatrixSetLink>
      {resource}
    </Layer>
    <TileMatrixSet><ows:Identifier>EPSG:4326</ows:Identifier>
      <ows:SupportedCRS>urn:ogc:def:crs:EPSG::4326</ows:SupportedCRS></TileMatrixSet>
    {_matrices("WebMercator", prefix)}
  </Contents>
</Capabilities>""".encode()


OGC = "https://maps.example.com/ogcapi/collections/bluemarble/map/tiles"
OGC_SET = OGC + "/WebMercatorQuad"
OGC_TILESETS = b"""{"tilesets": [
  {"tileMatrixSetURI": "http://www.opengis.net/def/tilematrixset/OGC/1.0/WorldCRS84Quad",
   "links": [{"rel": "self", "href": "WorldCRS84Quad"}]},
  {"tileMatrixSetURI": "http://www.opengis.net/def/tilematrixset/OGC/1.0/WebMercatorQuad",
   "links": [{"rel": "self", "href": "https://maps.example.com/ogcapi/collections/bluemarble/map/tiles/WebMercatorQuad"}]}
]}"""
OGC_TILESET = b"""{"title": "Blue Marble", "dataType": "map",
  "tileMatrixSetURI": "http://www.opengis.net/def/tilematrixset/OGC/1.0/WebMercatorQuad",
  "tileMatrixSetLimits": [{"tileMatrix": "0", "minTileRow": 0, "maxTileRow": 0, "minTileCol": 0, "maxTileCol": 0},
                          {"tileMatrix": "7", "minTileRow": 0, "maxTileRow": 127, "minTileCol": 0, "maxTileCol": 127}],
  "links": [{"rel": "self", "href": "WebMercatorQuad"},
            {"rel": "item", "type": "image/jpeg", "templated": true,
             "href": "WebMercatorQuad/{tileMatrix}/{tileRow}/{tileCol}.jpg"},
            {"rel": "item", "type": "image/png", "templated": true,
             "href": "WebMercatorQuad/{tileMatrix}/{tileRow}/{tileCol}.png"}]}"""
OGC_VECTOR = OGC.replace("/map/tiles", "/tiles") + "/WebMercatorQuad"


@pytest.fixture
def services(monkeypatch, tmp_path):
    recorded = {
        WMS_CAPS: WMS_130,
        WMS_OLD: WMS_111,
        WMTS_CAPS: _wmts_caps(),
        IGBP_COLORMAP: (FIX / "MODIS_IGBP_Land_Cover_Type.xml").read_bytes(),
        OGC + "?f=json": OGC_TILESETS,
        OGC_SET + "?f=json": OGC_TILESET,
        OGC_VECTOR + "?f=json": OGC_TILESET.replace(b'"map"', b'"vector"'),
    }
    asked = []

    def fetch(url):
        asked.append(url)
        if url not in recorded:
            raise tiles.CloudError(f"Request failed (404): {url}", status=404)
        return recorded[url]

    monkeypatch.setattr(tiles, "_fetch", fetch)
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path))
    tiles.clear_cache()
    return recorded


def _query(template):
    u = urllib.parse.urlsplit(template)
    return u.scheme + "://" + u.netloc + u.path, {k.upper(): v for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)}


# ---- WMS

def test_a_wms_layer_becomes_a_getmap_template_per_map_tile(services):
    template, viz = tiles.wms(WMS_CAPS, "fires")
    base, q = _query(template)
    assert base == "https://maps.example.com/geoserver/ows"
    assert q["MAP"] == "fires"  # the GetMap address's own parameters are kept
    assert q["SERVICE"] == "WMS" and q["REQUEST"] == "GetMap" and q["VERSION"] == "1.3.0"
    assert q["LAYERS"] == "fires" and q["STYLES"] == "" and q["CRS"] == "EPSG:3857"
    assert q["WIDTH"] == "256" and q["HEIGHT"] == "256" and q["FORMAT"] == "image/png"
    assert q["TRANSPARENT"] == "TRUE"
    assert "BBOX={bbox-epsg-3857}" in template  # filled by the viewer for each tile
    # a legend graphic is a picture, not classes: none are guessed from it
    assert viz == {"name": "Active fires"}


def test_wms_from_the_service_url_alone_asks_for_its_capabilities(services):
    assert tiles.wms(WMS, "perimeters")[1]["name"] == "Perimeters"


def test_wms_1_1_1_uses_srs_and_the_old_web_mercator_code(services):
    template, viz = tiles.wms(WMS_OLD, "roads")
    _, q = _query(template)
    assert q["VERSION"] == "1.1.1" and q["SRS"] == "EPSG:900913" and "CRS" not in q
    assert q["MAP"] == "/maps/a.map"
    assert viz["name"] == "Roads"


def test_a_wms_layer_it_does_not_have_names_the_ones_it_has(services):
    with pytest.raises(ValueError, match="fires, perimeters"):
        tiles.wms(WMS_CAPS, "nope")
    with pytest.raises(ValueError, match=r"viz\[.layers.\].*fires, perimeters"):
        mapper().addLayer(WMS_CAPS)


def test_several_wms_layers_draw_in_one_getmap(services):
    _, q = _query(tiles.wms(WMS_CAPS, ["fires", "perimeters"])[0])
    assert q["LAYERS"] == "fires,perimeters"


def test_map_add_layer_takes_a_wms_url_with_viz_layers(services):
    m = mapper()
    m.addLayer(WMS_CAPS, {"layers": "fires", "opacity": 0.5, "canAreaChart": True})
    (layer,) = m.document()["layers"]
    assert layer["type"] == "xyz" and "{bbox-epsg-3857}" in layer["source"]["url"]
    assert layer["name"] == "Active fires" and layer["opacity"] == 0.5
    assert layer["viz"] == {"canAreaChart": True}


def test_a_tile_template_with_a_bbox_is_a_tile_layer():
    t = "https://x.example.com/wms?SERVICE=WMS&REQUEST=GetMap&BBOX={bbox-epsg-3857}&WIDTH=256&HEIGHT=256"
    assert classify(t) == ("xyz", t)
    m = mapper()
    m.addLayer(t, {}, "W")
    m.addTileLayer(t.replace("{bbox-epsg-3857}", "{bbox}"), name="W2")
    assert [lay["source"]["url"] for lay in m.document()["layers"]] == [t, t.replace("{bbox-epsg-3857}", "{bbox}")]


@pytest.mark.parametrize("url, kind", [
    (WMS_CAPS, "wms"),
    ("https://maps.example.com/geoserver/wms", "wms"),
    ("https://x.example.com/arcgis/services/a/MapServer/WMSServer?request=GetCapabilities&service=WMS", "wms"),
    (WMS_OLD, "wms"),
    (WMTS_CAPS, "wmts"),
    ("https://x.example.com/arcgis/rest/services/a/MapServer/WMTS/1.0.0/WMTSCapabilities.xml", "wmts"),
    (OGC, "ogctiles"),
    (OGC_SET, "ogctiles"),
    (OGC_SET + "/{tileMatrix}/{tileRow}/{tileCol}?f=png", "ogctiles"),
])
def test_classify_knows_map_services(url, kind):
    assert classify(url) == (kind, url)


# ---- WMTS by KVP

def test_a_wmts_kvp_layer_becomes_a_get_tile_template(services):
    template, viz = tiles.wmts(WMTS_CAPS, "landcover")
    base, q = _query(template)
    assert base == WMTS
    assert q["SERVICE"] == "WMTS" and q["REQUEST"] == "GetTile" and q["VERSION"] == "1.0.0"
    assert q["LAYER"] == "landcover" and q["STYLE"] == "default" and q["TILEMATRIXSET"] == "WebMercator"
    assert q["FORMAT"] == "image/png"
    assert "TILEMATRIX={z}" in template and "TILEROW={y}" in template and "TILECOL={x}" in template
    assert viz["name"] == "Land cover" and viz["maxZoom"] == 3
    # the colormap the layer links: its classes
    assert viz["classLegendDict"]["Evergreen Needleleaf Forests"] == "218a21"


def test_wmts_matrices_named_with_a_prefix_keep_it(services):
    services[WMTS_CAPS] = _wmts_caps(prefix="EPSG:3857:")
    template, _ = tiles.wmts(WMTS_CAPS, "landcover")
    assert "TILEMATRIX=EPSG:3857:{z}" in template


def test_wmts_rest_resource_urls_are_used_when_published(services):
    services[WMTS_CAPS] = _wmts_caps(resource='<ResourceURL format="image/png" resourceType="tile" template='
                                              '"https://wmts.example.com/rest/landcover/{Style}/{TileMatrixSet}/'
                                              '{TileMatrix}/{TileRow}/{TileCol}.png"/>')
    template, _ = tiles.wmts(WMTS_CAPS, "landcover")
    assert template == "https://wmts.example.com/rest/landcover/default/WebMercator/{z}/{y}/{x}.png"


def test_wmts_without_a_web_mercator_set_says_so(services):
    services[WMTS_CAPS] = _wmts_caps().replace(b"<TileMatrixSet>WebMercator</TileMatrixSet>", b"")
    with pytest.raises(ValueError, match="Web Mercator"):
        tiles.wmts(WMTS_CAPS, "landcover")


def test_map_add_layer_takes_a_wmts_url_and_auto_viz_reads_a_kvp_template(services):
    m = mapper()
    m.addLayer(WMTS_CAPS, {"layers": "landcover"})
    layer = m.document()["layers"][0]
    assert layer["type"] == "xyz" and layer["source"]["maxZoom"] == 3
    assert layer["viz"]["classLegendDict"]["Water Bodies"]
    # the template alone, with autoViz: the capabilities are found from it
    viz = tiles.describe(layer["source"]["url"])
    assert viz["classLegendDict"] == layer["viz"]["classLegendDict"]


# ---- OGC API Tiles

def test_an_ogc_tileset_becomes_its_xyz_template(services):
    template, viz = tiles.ogc_tiles(OGC_SET)
    assert template == OGC_SET + "/{z}/{y}/{x}.png"
    assert viz == {"name": "Blue Marble", "maxZoom": 7}


def test_an_ogc_tilesets_list_picks_web_mercator(services):
    assert tiles.ogc_tiles(OGC)[0] == OGC_SET + "/{z}/{y}/{x}.png"


def test_an_ogc_tile_template_needs_no_request(services):
    t = OGC_SET + "/{tileMatrix}/{tileRow}/{tileCol}?f=png"
    assert tiles.ogc_tiles(t) == (OGC_SET + "/{z}/{y}/{x}?f=png", {})


def test_ogc_vector_tiles_point_to_features(services):
    with pytest.raises(ValueError, match="OGC API Features"):
        tiles.ogc_tiles(OGC_VECTOR)


def test_map_add_layer_takes_an_ogc_tileset(services):
    m = mapper()
    m.addLayer(OGC_SET)
    layer = m.document()["layers"][0]
    assert layer["type"] == "xyz" and layer["source"] == {"url": OGC_SET + "/{z}/{y}/{x}.png", "maxZoom": 7}
    assert layer["name"] == "Blue Marble"


# ---- legends of WMS and WMTS layers

PNG = b"\x89PNG\r\n\x1a\n" + b"legend"
NLCD_LEGEND = (FIX / "mrlc_nlcd2021_legend.json").read_bytes()


def _legend_server(monkeypatch, tmp_path, recorded):
    def fetch(url):
        for key, body in recorded.items():
            if (callable(key) and key(url)) or key == url:
                return body
        raise tiles.CloudError(f"Request failed (404): {url}", status=404)
    monkeypatch.setattr(tiles, "_fetch", fetch)
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path))
    tiles.clear_cache()


def _json_legend(url):
    q = _query(url)[1]
    return q.get("REQUEST") == "GetLegendGraphic" and q.get("FORMAT") == "application/json" and q.get("LAYER") == "fires"


def test_a_geoserver_wms_layer_gets_its_classes_from_its_json_legend(monkeypatch, tmp_path):
    """GeoServer (MRLC's NLCD among them) gives a layer's colormap as JSON:
    each class's label, value and color. The viz gets the legend, and each
    color's value for Query; transparent entries are left out."""
    _legend_server(monkeypatch, tmp_path, {WMS_CAPS: WMS_130, _json_legend: NLCD_LEGEND})
    template, viz = tiles.wms(WMS_CAPS, "fires")
    legend = viz["classLegendDict"]
    assert legend["Open Water (11)"] == "476ba0" and legend["Emergent Herbaceous Wetlands (95)"] == "70a3ba"
    assert "0" not in legend and len(legend) == 21  # 17 conterminous classes and 4 Alaska only
    assert ["476ba0", 11] in viz["colorValues"]
    assert "legend" not in viz


def test_a_wms_layer_with_no_json_legend_shows_its_legend_picture(monkeypatch, tmp_path):
    _legend_server(monkeypatch, tmp_path, {WMS_CAPS: WMS_130, "https://maps.example.com/legend.png": PNG})
    _, viz = tiles.wms(WMS_CAPS, "fires")
    assert viz["legend"]["type"] == "picture" and viz["legend"]["title"] == "Active fires"
    assert viz["legend"]["src"] == "data:image/png;base64," + __import__("base64").b64encode(PNG).decode()
    assert "classLegendDict" not in viz


def test_a_getmap_address_that_names_the_service_is_not_given_it_twice(monkeypatch, tmp_path):
    caps = WMS_130.replace(b"geoserver/ows?map=fires&amp;", b"geoserver/ows?SERVICE=WMS&amp;")
    _legend_server(monkeypatch, tmp_path, {WMS_CAPS: caps})
    template, _ = tiles.wms(WMS_CAPS, "perimeters")
    assert template.upper().count("SERVICE=") == 1


def test_a_wmts_layer_with_a_legend_url_shows_its_legend_picture(monkeypatch, tmp_path):
    caps = _wmts_caps().replace(
        b'<Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>',
        b'<Style isDefault="true"><ows:Identifier>default</ows:Identifier>'
        b'<LegendURL format="image/png" xlink:href="https://maps.example.com/wmts-legend.png"/></Style>'
    )
    caps = caps[:caps.index(b"<ows:Metadata")] + caps[caps.index(b"/>", caps.index(b"<ows:Metadata")) + 2:]
    _legend_server(monkeypatch, tmp_path, {WMTS_CAPS: caps, "https://maps.example.com/wmts-legend.png": PNG})
    _, viz = tiles.wmts(WMTS_CAPS, "landcover")
    assert viz["legend"]["type"] == "picture" and viz["legend"]["src"].startswith("data:image/png;base64,")


def test_a_legend_of_your_own_replaces_the_services_picture(monkeypatch, tmp_path):
    from georest.view import mapper
    _legend_server(monkeypatch, tmp_path, {WMS_CAPS: WMS_130, "https://maps.example.com/legend.png": PNG})
    m = mapper()
    m.addLayer(WMS_CAPS, {"layers": "fires"}, "Theirs")
    m.addLayer(WMS_CAPS, {"layers": "fires", "classLegendDict": {"Fire": "ff0000"}}, "Mine")
    theirs, mine = (l["viz"] for l in m.document()["layers"])
    assert theirs["legend"]["type"] == "picture"
    assert "legend" not in mine and mine["classLegendDict"] == {"Fire": "ff0000"}
