"""Fire weather from georest's weather files: the Fosberg Fire Weather Index.

The Fosberg index (Fosberg 1978; Goodrick 2002) combines temperature,
relative humidity and wind speed into one 0 to 100 number; above about 50
is critical. It is computed cell by cell and then summarized, because the
index of an average day is not the average of the index.

Example::

    from georest.weather.hrrr import getHRRR
    from georest.weather.fireweather import fosberg_table

    area = [-105.40, 39.88, -105.08, 40.06]
    hours = getHRRR(area, "2021-12-30T15:00", "2021-12-31T00:00",
                    ["temperature_2m", "relative_humidity_2m", "wind"])
    fosberg_table(hours, area)

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MPH_PER_MS = 2.23694
#: the bands :func:`fosberg_table` reads
BANDS = ("temperature_2m", "relative_humidity_2m", "u", "v")


def fosberg(t_c, rh, wind_ms):
    """The Fosberg Fire Weather Index (0 to 100) from temperature (C),
    relative humidity (%) and wind speed (m/s): numbers or numpy arrays."""
    t_f = np.asarray(t_c, dtype="float64") * 9 / 5 + 32
    rh = np.asarray(rh, dtype="float64")
    mph = np.asarray(wind_ms, dtype="float64") * MPH_PER_MS
    # equilibrium moisture content (Simard 1968), in three humidity ranges
    m = np.where(rh < 10, 0.03229 + 0.281073 * rh - 0.000578 * rh * t_f,
                 np.where(rh <= 50, 2.22749 + 0.160107 * rh - 0.01478 * t_f,
                          21.0606 + 0.005565 * rh ** 2 - 0.00035 * rh * t_f - 0.483199 * rh))
    r = m / 30
    eta = 1 - 2 * r + 1.5 * r ** 2 - 0.5 * r ** 3
    out = np.minimum(eta * np.sqrt(1 + mph ** 2) / 0.3002, 100)
    return float(out) if out.ndim == 0 else out


def fosberg_table(hours, area) -> pd.DataFrame:
    """Fire weather over ``area`` hour by hour, from a weather series with
    temperature, relative humidity and wind (``getHRRR(..., ["temperature_2m",
    "relative_humidity_2m", "wind"])``, or any ``{valid time: COG}``).

    One row per hour: ``valid_time``, the Fosberg index's mean and max over
    the cells, mean temperature (C) and humidity (%), mean wind speed (m/s)
    and the direction it blows from (degrees, from the mean wind vector).
    """
    from ..cog import open_cog
    rows = []
    for label, path in hours.items():
        src = open_cog(path)
        names = list(src.describe().bands)
        missing = [b for b in BANDS if b not in names]
        if missing:
            raise ValueError(f"{label}: the file has no {', '.join(missing)} band; fetch temperature_2m, "
                             f"relative_humidity_2m and wind")
        win = src.read(area)
        c = {b: np.ma.filled(win.data[names.index(b)].astype("float64"), np.nan).ravel() for b in BANDS}
        ok = np.isfinite(c["temperature_2m"]) & np.isfinite(c["relative_humidity_2m"]) & np.isfinite(c["u"])
        c = {b: v[ok] for b, v in c.items()}
        speed = np.hypot(c["u"], c["v"])
        f = np.atleast_1d(fosberg(c["temperature_2m"], c["relative_humidity_2m"], speed))
        u, v = c["u"].mean(), c["v"].mean()
        rows.append({"valid_time": pd.Timestamp(label), "fosberg_mean": float(f.mean()), "fosberg_max": float(f.max()),
                     "temperature_2m": float(c["temperature_2m"].mean()),
                     "relative_humidity_2m": float(c["relative_humidity_2m"].mean()),
                     "wind_ms": float(speed.mean()), "wind_from_deg": math.degrees(math.atan2(-u, -v)) % 360})
    return pd.DataFrame(rows)
