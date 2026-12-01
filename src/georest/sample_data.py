"""Small real datasets for the examples: land cover, NDVI, true color,
elevation and wind, clipped west of Fort Collins, Colorado (see
examples/data/SOURCES.md for each file's source and license).

``paths()`` returns their file paths: the repository's own files in a
development copy of georest, and otherwise files downloaded once (from this
release's tag, or main when the tag does not have them) into a folder.

    >>> from georest import sample_data
    >>> files = sample_data.paths()
    >>> files["landcover"]["2023"]

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json
import os
import pathlib
import urllib.error
import urllib.request

from . import __version__

#: where an installed georest downloads the files ({ref}: a tag or main)
RAW = "https://raw.githubusercontent.com/redcastle-resources/georest/{ref}/examples/data/raster/{name}"
DEFAULT_DEST = "georest_example_data"


def _local_dir():
    """The repository's example data folder, in a development copy."""
    from .view._map import view_assets
    here = pathlib.Path(os.path.realpath(__file__)).parents[2] / "examples" / "data" / "raster"
    if view_assets() == "local" and (here / "manifest.json").exists():
        return here
    return None


def _download(name, dest):
    """Fetch one file into dest (once): this release's tag, else main."""
    target = dest / name
    if target.exists() and target.stat().st_size > 0:
        return target
    last = None
    for ref in (f"v{__version__}", "main"):
        try:
            with urllib.request.urlopen(RAW.format(ref=ref, name=name), timeout=60) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 404:
                continue
            raise
        if ref == "main":
            print(f"georest example data: {name} came from main (this release's tag does not have it).", flush=True)
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return target
    raise FileNotFoundError(f"Could not download the example file {name}: {last}")


def paths(dest=None) -> dict:
    """The example files' paths: ``landcover`` (year -> path, 2017 to 2023),
    ``ndvi`` ("2024-01" -> path, monthly), ``true_color`` (July 2024),
    ``elevation``, and ``wind`` ("2021-12-30T18" -> path, hourly u and v).

    In a development copy these are the repository's files; otherwise they are
    downloaded once into ``dest`` (default ``georest_example_data``)."""
    local = _local_dir()
    if local is not None:
        base = local
        manifest = json.loads((local / "manifest.json").read_text(encoding="utf-8"))
    else:
        base = pathlib.Path(dest or DEFAULT_DEST)
        base.mkdir(parents=True, exist_ok=True)
        manifest = json.loads(_download("manifest.json", base).read_text(encoding="utf-8"))

    def file(name):
        return str(base / name if local is not None else _download(name, base))

    return {"landcover": {k: file(v) for k, v in manifest["landcover"].items()},
            "ndvi": {k: file(v) for k, v in manifest["ndvi"].items()},
            "true_color": file(manifest["true_color"]),
            "elevation": file(manifest["elevation"]),
            "wind": {k: file(v) for k, v in manifest["wind"].items()}}
