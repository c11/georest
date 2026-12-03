"""georest.cog: Cloud Optimized GeoTIFFs from anywhere, as sources.

A COG can be a local file, or remote over ``https://``, ``s3://``, ``gs://``
or any GDAL ``/vsi...`` path. Every file is checked when it is opened: a
local file that is not a COG is converted once into a cache; a remote one
is served with a warning when it is small, and refused when it is large
(``REMOTE_NON_COG_MAX_BYTES``), because reading it would mean downloading
most of it. ``to_cog`` is the fix the messages name.

rasterio, rio-tiler and rio-cogeo come with georest.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
try:
    import rasterio  # noqa: F401
    import rio_cogeo  # noqa: F401
    import rio_tiler  # noqa: F401
except ImportError as e:  # pragma: no cover - depends on the install
    raise ImportError("COG support needs rasterio, rio-tiler and rio-cogeo, which georest installs; "
                      "reinstall it: pip install --force-reinstall georest") from e

#: A remote file that is not a COG is served (with a warning) up to this
#: size, and refused above it. Raise it to accept the cost.
REMOTE_NON_COG_MAX_BYTES = 50 * 1024 * 1024

from ._check import cache_dir, checked_path, gdal_path, is_remote  # noqa: E402
from ._source import (  # noqa: E402
    MAX_READ_PIXELS,
    TRANSPARENT_PNG,
    COGSource,
    encode_png,
    open_cog,
    point_values,
    zonal_stats,
)
from ._write import read_classes, to_cog, write_cog  # noqa: E402
from ._examples import make_test_cogs  # noqa: E402

__all__ = ["make_test_cogs", "COGSource", "MAX_READ_PIXELS", "TRANSPARENT_PNG", "encode_png", "open_cog", "point_values",
           "zonal_stats", "REMOTE_NON_COG_MAX_BYTES", "cache_dir", "checked_path", "gdal_path", "is_remote", "read_classes",
           "to_cog", "write_cog"]
