"""Small JSON documents kept on disk between processes, with an age limit.

Catalog listings (STAC Index's list of catalogs, a catalog's collections)
change over days, not seconds, and fetching them again in every new process
is slow for the caller and rude to the server. They are kept as JSON files
under ``$GEOREST_CACHE/stac`` (default ``~/.cache/georest/stac``).

A cache folder that cannot be written costs a refetch, nothing else.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import time
from typing import Any

#: one day, in seconds
DAY = 86_400


def folder() -> pathlib.Path:
    """Where the documents are kept: ``$GEOREST_CACHE/stac``."""
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    return pathlib.Path(root) / "stac"


def _path(key: str) -> pathlib.Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in key)[:60]
    return folder() / f"{safe}-{hashlib.sha256(key.encode()).hexdigest()[:16]}.json"


def get(key: str, max_age: float) -> Any:
    """The document stored under ``key`` if younger than ``max_age`` seconds, else None."""
    path = _path(key)
    try:
        if time.time() - path.stat().st_mtime >= max_age:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def put(key: str, value: Any) -> None:
    """Store ``value`` (JSON-serializable) under ``key``."""
    path = _path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(f".{os.getpid()}.part")
        part.write_text(json.dumps(value), encoding="utf-8")
        os.replace(part, path)
    except OSError:
        pass


def forget(key: str) -> None:
    """Remove what is stored under ``key``, if anything."""
    try:
        _path(key).unlink()
    except OSError:
        pass
