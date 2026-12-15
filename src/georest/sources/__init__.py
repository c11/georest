"""georest.sources: one interface for every kind of geo data.

Every output geeViz makes (map layers, charts, pictures, reports) needs three
things from its data: describe it, render an image of an area, and sample
numbers at points and inside shapes. A ``Source`` answers those for one layer
of data; a ``Collection`` for a series of them. COGs are the first kind
(``georest.cog``); ArcGIS services, vector data and STAC follow, and geeViz
implements Earth Engine as one more.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from ._base import (
    STATS,
    TRANSITION_COLUMNS,
    Collection,
    Source,
    SourceInfo,
    Window,
    check_options,
    summarize,
)
from ._geom import features_of, geometry_of
from ._mosaic import MosaicSource
from ._stack import StackSource

__all__ = ["MosaicSource", "StackSource", "STATS", "TRANSITION_COLUMNS", "Collection", "Source", "SourceInfo", "Window", "check_options",
           "summarize", "features_of", "geometry_of"]
