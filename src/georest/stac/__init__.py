"""georest.stac: find cloud-native geospatial data, as the portal search
finds ArcGIS services.

Searches public STAC catalogs (APIs such as Earth Search, Planetary Computer,
USGS LandsatLook and NASA CMR, static catalogs, and Portolan catalogs) and
returns plain dicts that go straight onto a georest map or into analysis.
Standard library only; opening what is found uses the format's extra.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from ._assets import KINDS, opens_as
from ._http import STACError
from ._results import Results

__all__ = ["KINDS", "Results", "STACError", "opens_as"]
