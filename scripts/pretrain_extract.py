"""Training inputs for georest.weather.learn's pretrained downscalers.

A maintainer's script: it uses Earth Engine (through geeViz) to sample three
forecast models at fixed points across the lower 48, the inputs that are
paired with HRRR (sampled locally by georest.weather.hrrr.sample_points) to
train the models. HRRR is not in Earth Engine; GFS, ECMWF's IFS and
WeatherNext 3 are:

    NOAA/GFS0P25                                                   GFS, 0.25 degree
    ECMWF/NRT_FORECAST/IFS/OPER                                    ECMWF IFS, 0.25 degree (from 2024-11-12)
    projects/gcp-public-data-weathernext/assets/weathernext_3_0_0_0p1deg   WeatherNext 3, 0.1 degree, ensemble mean

Every 00z run from START to END, at leads LEADS, bilinear at the points; one
batch export per month to Cloud Storage (frames where a model is missing are
left out, not fatal). Steps:

    python scripts/pretrain_extract.py points      # the points, kept in OUT/points.csv
    python scripts/pretrain_extract.py export      # one Earth Engine task per month
    python scripts/pretrain_extract.py status      # how the tasks are doing
    python scripts/pretrain_extract.py download    # the CSVs to OUT (the bucket keeps them 30 days)
    python scripts/pretrain_extract.py hrrr        # HRRR at the points, every valid time, by month (local)

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
import datetime
import json
import os
import pathlib
import sys

START = datetime.date(2024, 11, 13)
END = datetime.date(2026, 11, 30)  # the last run (its 72 h lead is in the past)
LEADS = (6, 24, 48, 72)
N_POINTS = 5000
SEED = 2026
BUCKET = "geeviz-hrrr-example-cache"
PREFIX = "training/pretrain_v1"
OUT = pathlib.Path(os.environ.get("GEOREST_CACHE") or pathlib.Path.home() / ".cache" / "georest") / "pretrain" / "v1"
NAMES = ["t2m", "td2m", "u", "v"]
#: (collection, the lead property, bands, offset to C for temperatures)
MODELS = {
    "gfs": ("NOAA/GFS0P25", "forecast_hours",
            ["temperature_2m_above_ground", "dew_point_temperature_2m_above_ground",
             "u_component_of_wind_10m_above_ground", "v_component_of_wind_10m_above_ground"], 0.0),
    "euro": ("ECMWF/NRT_FORECAST/IFS/OPER", "forecast_hours",
             ["temperature_2m_sfc", "dewpoint_temperature_2m_sfc", "u_component_of_wind_10m_sfc",
              "v_component_of_wind_10m_sfc"], 0.0),
    "wn": ("projects/gcp-public-data-weathernext/assets/weathernext_3_0_0_0p1deg", "forecast_hour",
           ["temperature_2m_mean", "dewpoint_temperature_2m_mean", "u_component_of_wind_10m_mean",
            "v_component_of_wind_10m_mean"], -273.15),
}
COLUMNS = ["pid", "init", "lead"] + [f"{m}_{n}" for m in MODELS for n in NAMES]
TASKS = OUT / "tasks.json"


def _ee():
    import ee
    import geeViz.geeView  # noqa: F401  (signs in to Earth Engine)
    return ee


def points():
    """N_POINTS random points over the lower 48's land, kept as a CSV."""
    ee = _ee()
    states = ee.FeatureCollection("TIGER/2018/States").filter(
        ee.Filter.inList("STUSPS", ["AK", "HI", "PR", "VI", "GU", "MP", "AS"]).Not())
    conus = states.geometry().dissolve(maxError=5000)
    coords = ee.FeatureCollection.randomPoints(conus, N_POINTS, SEED).geometry().coordinates().getInfo()
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "points.csv", "w", encoding="utf-8") as f:
        f.write("pid,lon,lat\n")
        for i, (lon, lat) in enumerate(coords):
            f.write(f"{i},{lon:.6f},{lat:.6f}\n")
    print(f"{len(coords)} points in {OUT / 'points.csv'}")


def _read_points():
    import csv
    with open(OUT / "points.csv", encoding="utf-8") as f:
        return [(int(r["pid"]), float(r["lon"]), float(r["lat"])) for r in csv.DictReader(f)]


def _frame(ee, pts, init, lead):
    """One run at one lead, all three models bilinear at the points; empty
    when a model has no image for it."""
    init = ee.Date(init)
    imgs, sizes = [], []
    for key, (cid, lead_prop, bands, offset) in MODELS.items():
        ic = ee.ImageCollection(cid).filterDate(init, init.advance(1, "hour")).filter(ee.Filter.eq(lead_prop, lead))
        sizes.append(ic.size())
        raw = ee.Image(ic.first())
        if key == "gfs":
            raw = _gfs_with_dewpoint(ee, raw)
        img = raw.select(bands, NAMES)
        img = img.addBands(img.select(["t2m", "td2m"]).add(offset), overwrite=True).resample("bilinear")
        imgs.append(img.rename([f"{key}_{n}" for n in NAMES]))
    have = sizes[0].min(sizes[1]).min(sizes[2])
    sampled = ee.Image.cat(imgs).reduceRegions(pts, ee.Reducer.first(), 1000).map(
        lambda f: f.set({"init": init.millis(), "lead": lead}).setGeometry(None))
    return ee.FeatureCollection(ee.Algorithms.If(have.gt(0), sampled, ee.FeatureCollection([])))


def _gfs_with_dewpoint(ee, img):
    """GFS images before about February 2025 have no dewpoint band in Earth
    Engine; there it is derived from temperature and relative humidity
    (Magnus, within a few tenths of a degree). Elsewhere GFS's own is kept."""
    t = img.select("temperature_2m_above_ground")
    rh = img.select("relative_humidity_2m_above_ground").max(1)
    gamma = rh.divide(100).log().add(t.multiply(17.625).divide(t.add(243.04)))
    td = gamma.multiply(243.04).divide(ee.Image(17.625).subtract(gamma)).rename("dew_point_temperature_2m_above_ground")
    has = img.bandNames().contains("dew_point_temperature_2m_above_ground")
    return ee.Image(ee.Algorithms.If(has, img, img.addBands(td)))


def _months():
    d = START.replace(day=1)
    while d <= END:
        nxt = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        yield d, nxt
        d = nxt


def export():
    """One batch export per month (its 00z runs at LEADS) to Cloud Storage."""
    ee = _ee()
    pts = ee.FeatureCollection([ee.Feature(ee.Geometry.Point([lon, lat]), {"pid": pid})
                                for pid, lon, lat in _read_points()])
    done = json.loads(TASKS.read_text()) if TASKS.exists() else {}
    for first, nxt in _months():
        label = f"{first:%Y-%m}"
        if label in done:
            continue
        days = [first + datetime.timedelta(days=k) for k in range((nxt - first).days)]
        days = [d for d in days if START <= d <= END]
        frames = [_frame(ee, pts, f"{d:%Y-%m-%d}T00:00:00Z", lead) for d in days for lead in LEADS]
        fc = ee.FeatureCollection(frames).flatten()
        task = ee.batch.Export.table.toCloudStorage(collection=fc, description=f"pretrain_v1_{label}", bucket=BUCKET,
                                                    fileNamePrefix=f"{PREFIX}/{label}", fileFormat="CSV",
                                                    selectors=COLUMNS)
        task.start()
        done[label] = task.id
        TASKS.write_text(json.dumps(done, indent=1))
        print(f"{label}: {len(days)} runs x {len(LEADS)} leads, task {task.id}")


def status():
    ee = _ee()
    done = json.loads(TASKS.read_text())
    total = 0.0
    for label, tid in done.items():
        s = ee.data.getTaskStatus(tid)[0]
        total += s.get("batch_eecu_usage_seconds") or 0
        print(f"{label} {s['state']:10s} {(s.get('batch_eecu_usage_seconds') or 0) / 3600:6.2f} EECU-h "
              f"{s.get('error_message') or ''}")
    print(f"total {total / 3600:.1f} EECU-hours so far")


def download():
    from google.cloud import storage
    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    for blob in storage.Client().bucket(BUCKET).list_blobs(prefix=PREFIX + "/"):
        target = OUT / pathlib.Path(blob.name).name
        if not target.exists() or target.stat().st_size != blob.size:
            blob.download_to_filename(target)
            n += 1
    print(f"{n} file(s) downloaded to {OUT}")


def hrrr():
    """HRRR (the reference) at the points for every valid time the frames
    need: 00z and 06z (00z runs at 24, 48, 72 h, and 6 h). Read from NOAA by
    georest, kept by month as OUT/hrrr/YYYY-MM.csv; months already kept are
    skipped, so it can be stopped and run again."""
    import pandas as pd

    from georest.weather import hrrr as gh
    pts = _read_points()
    lons, lats = [p[1] for p in pts], [p[2] for p in pts]
    pids = [p[0] for p in pts]
    folder = OUT / "hrrr"
    folder.mkdir(parents=True, exist_ok=True)
    first_valid = START
    last_valid = END + datetime.timedelta(days=max(LEADS) // 24 + 1)
    for first, nxt in _months():
        start = max(first, first_valid)
        end = min(nxt, last_valid)
        target = folder / f"{first:%Y-%m}.csv"
        if target.exists() or start >= end:
            continue
        df = gh.sample_points(lons, lats, f"{start:%Y-%m-%d}T00:00", f"{end:%Y-%m-%d}T00:00",
                              ["temperature_2m", "dewpoint_2m", "wind"], hourStep=6, max_hours=200, verbose=False)
        df = df[pd.to_datetime(df["valid_time"]).dt.hour.isin([0, 6])].copy()
        df["pid"] = [pids[i] for i in df["point"]]
        df.drop(columns=["point"]).to_csv(target, index=False)
        print(f"{first:%Y-%m}: {df['valid_time'].nunique()} hours, {len(df):,} rows", flush=True)


if __name__ == "__main__":
    steps = {"points": points, "export": export, "status": status, "download": download, "hrrr": hrrr}
    if len(sys.argv) != 2 or sys.argv[1] not in steps:
        sys.exit(f"usage: python {sys.argv[0]} {{{'|'.join(steps)}}}")
    steps[sys.argv[1]]()
