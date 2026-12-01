"""HTTP for STAC: JSON in and out, standard library only.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .. import __version__

USER_AGENT = f"georest/{__version__}"
TIMEOUT = 30
#: waits before each retry, in seconds
BACKOFF = (1, 2, 4)
RETRY_STATUS = {429, 500, 502, 503, 504}


class STACError(RuntimeError):
    """A STAC request that failed: ``where`` (the catalog or URL), the
    reason, and the HTTP ``status`` when there was one."""

    def __init__(self, where, message, status=None):
        self.where = where
        self.status = status
        super().__init__(f"{where}: {message}")


def _reason(err) -> str:
    try:
        body = err.read().decode("utf-8", "replace")
    except Exception:
        return str(err)
    try:
        data = json.loads(body)
        for k in ("description", "detail", "message", "error"):
            if isinstance(data, dict) and data.get(k):
                return f"HTTP {err.code}: {data[k]}"
    except ValueError:
        pass
    return f"HTTP {err.code}: {body.strip() or err.reason}"


def get_json(url, *, body=None, headers=None, timeout=TIMEOUT) -> dict:
    """GET (or POST ``body`` as JSON) and return the JSON answer. Retries
    429, 500, 502, 503, 504 and dropped connections; raises STACError naming
    the URL and the server's reason."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    h = {"User-Agent": USER_AGENT, "Accept": "application/json, application/geo+json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    last = None
    for attempt in range(len(BACKOFF) + 1):
        req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = r.read()
            try:
                return json.loads(text)
            except ValueError:
                raise STACError(url, "the answer is not JSON") from None
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_STATUS:
                raise STACError(url, _reason(e), status=e.code) from None
            last = STACError(url, f"HTTP {e.code}", status=e.code)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = STACError(url, f"could not be reached ({getattr(e, 'reason', e)})")
        if attempt < len(BACKOFF):
            time.sleep(BACKOFF[attempt])
    raise last
