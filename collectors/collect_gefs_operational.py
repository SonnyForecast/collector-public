#!/usr/bin/env python3
"""NOAA GEFS operational forecasts, 2020–2021, at the spot-forecast weather points and regions: fills the 2020 gap
between the GEFSv12 reforecast (2015–2019, history_gefs_rf) and the ECMWF ENS archive (from 15 Oct 2020), and gives
an overlap with ENS (Oct 2020 – Dec 2021) to fit a per-source mapping. Source: AWS open data bucket noaa-gefs-pds
(NOAA, no restrictions on use); 00 UTC control run (gec00), leads 45–96 h (as the reforecast collector).

Two models in the archive (column `model`):
  gefs_v11  runs to 22 Sep 2020: 1.0° grid, 6-hourly steps (leads 48, 54 … 96); files gefs.<d>/00/pgrb2a|pgrb2b/
            gec00.t00z.pgrb2[a|b]f<LL>. Radiation: mean over the 6 h ending at the step (ghi_span_h = 6).
  gefs_v12  runs from 23 Sep 2020 (same model as the reforecast): 0.5° grid, 3-hourly; files gefs.<d>/00/atmos/
            pgrb2ap5|pgrb2bp5/gec00.t00z.pgrb2[a|b].0p50.f<LLL>. Radiation converted to the 3-h mean ending at the
            step as in the reforecast collector (ghi_span_h = 3).
Fields: 100 m wind (pgrb2b), 2 m temperature and surface short-wave (pgrb2a). Points = nearest grid cell, so v11
values are coarser than v12 / reforecast / ENS: use a weather-source flag or mapping when training on the splice.

Stored in HPFC-data data/weather_fc/history_gefs_op/ (layout and columns of history_gefs_rf, plus model, ghi_span_h):
  points/<point>/<yyyy-mm>.csv.gz, regions/<region>/<yyyy-mm>.csv.gz
Attribution: NOAA NCEP Global Ensemble Forecast System, via the NOAA Open Data Dissemination program.

  python collect_gefs_operational.py history [--start 2020-01-01] [--end 2021-12-31]
Resumable by month; stops after GEFS_OP_MAX_MIN minutes.
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_ecmwf_ens_history import BOX, region_weights, power_curve  # noqa: E402
from collect_gefs_reforecast import get, ranges, write  # noqa: E402

B = "https://noaa-gefs-pds.s3.amazonaws.com"
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
OUT = DATA_HOME / "data" / "weather_fc" / "history_gefs_op"
V12_FROM = pd.Timestamp("2020-09-23")
MAX_MIN = float(os.environ.get("GEFS_OP_MAX_MIN", 300))
THREADS = int(os.environ.get("GEFS_OP_THREADS", 16))
FIELDS = {"u": ("b", "UGRD", "100 m above ground"), "v": ("b", "VGRD", "100 m above ground"),
          "temp": ("a", "TMP", "2 m above ground"), "ghi": ("a", "DSWRF", "surface")}


class Model:
    def __init__(self, name, res, leads, fmt):
        self.name, self.res, self.leads, self.fmt = name, res, leads, fmt
        self.nlat, self.nlon = int(180 / res) + 1, int(360 / res)
        lat = 90 - res * np.arange(self.nlat)
        lon = res * np.arange(self.nlon)
        lon = np.where(lon > 180, lon - 360, lon)
        self.ib = np.where((lat <= BOX["lat"][0]) & (lat >= BOX["lat"][1]))[0]
        jb = np.where((lon >= BOX["lon"][0]) & (lon <= BOX["lon"][1]))[0]
        self.jb = jb[np.argsort(lon[jb])]
        self.blat, self.blon = lat[self.ib], lon[self.jb]

    def url(self, init, ab, h):
        return f"{B}/" + self.fmt.format(d=init.strftime("%Y%m%d"), ab=ab, h=h)

    def decode(self, buf):
        import eccodes
        g = eccodes.codes_new_from_message(buf)
        try:
            ni, nj = eccodes.codes_get(g, "Ni"), eccodes.codes_get(g, "Nj")
            if (nj, ni) != (self.nlat, self.nlon):
                raise ValueError(f"{self.name}: grid {nj}x{ni}, expected {self.nlat}x{self.nlon}")
            v = eccodes.codes_get_values(g).reshape(self.nlat, self.nlon)
        finally:
            eccodes.codes_release(g)
        return v[self.ib][:, self.jb].astype("float32")


V11 = Model("gefs_v11", 1.0, list(range(48, 97, 6)), "gefs.{d}/00/pgrb2{ab}/gec00.t00z.pgrb2{ab}f{h:02d}")
V12 = Model("gefs_v12", 0.5, list(range(45, 97, 3)), "gefs.{d}/00/atmos/pgrb2{ab}p5/gec00.t00z.pgrb2{ab}.0p50.f{h:03d}")


def one_init(init, M, pts_idx, W):
    """Rows for one 00 UTC control run, or None if any file is missing."""
    f = {k: {} for k in FIELDS}
    hours = sorted(set(M.leads) | ({h - 3 for h in M.leads} if M is V12 else set()))
    for h in hours:
        for ab in ("a", "b"):
            u = M.url(init, ab, h)
            idx = get(u + ".idx")
            if idx is None:
                if h in M.leads:
                    return None
                continue
            for key, (fab, var, level) in FIELDS.items():
                if fab != ab:
                    continue
                for hh, (a, b, span) in ranges(idx.decode(), var, level, [h]).items():
                    if hh == h:
                        f[key][h] = (M.decode(get(u, headers={"Range": f"bytes={a}-{b}"})), span)
    leads = [h for h in M.leads if all(h in f[k] for k in FIELDS)]
    if not leads:
        return None
    base = {"init_utc": np.repeat(init.strftime("%Y-%m-%d %H:%M"), len(leads)), "lead_h": leads,
            "valid_utc": [(init + pd.Timedelta(hours=h)).strftime("%Y-%m-%d %H:%M") for h in leads],
            "model": M.name, "ghi_span_h": 6 if M is V11 else 3}
    ws = np.stack([np.hypot(f["u"][h][0], f["v"][h][0]) for h in leads])
    tc = np.stack([f["temp"][h][0] - 273.15 for h in leads])
    gh = []
    for h in leads:
        a, span = f["ghi"][h]
        if M is V12 and span == 6:                       # 3-h mean ending at h from the 6-h since-reset mean
            prev = f["ghi"].get(h - 3)
            a = 2 * a - prev[0] if prev is not None and prev[1] == 3 else np.full_like(a, np.nan)
        elif M is V12 and span != 3 or M is V11 and span != 6:
            a = np.full_like(a, np.nan)
        gh.append(np.maximum(a, 0))
    per = {"wind100_ms": ws, "ghi_wm2": np.stack(gh), "temp_c": tc}
    prow = {}
    for p, (i, j) in pts_idx.items():
        d = dict(base)
        for k, x in per.items():
            d[f"{k}_ctl"] = x[:, i, j]
        prow[p] = pd.DataFrame(d)
    sub = {"wind_cf": power_curve(ws), "ghi_wm2": per["ghi_wm2"], "temp_c": tc}
    rrow = {}
    for r, w in W.items():
        d = dict(base)
        for k, x in sub.items():
            d[f"{k}_ctl"] = np.einsum("lij,ij->l", np.nan_to_num(x), w) if w.sum() > 0 else np.full(len(leads), np.nan)
        rrow[r] = pd.DataFrame(d)
    return prow, rrow


def history(start, end):
    t0 = time.time()
    pts = pd.read_csv(POINTS)
    setup = {}
    for M in (V11, V12):
        idx = {p.point: (int(np.abs(M.blat - p.lat).argmin()), int(np.abs(M.blon - p.lon).argmin())) for p in pts.itertuples()}
        setup[M.name] = (idx, region_weights(M.blat, M.blon))
    names = [f"points/{p}" for p in pts.point] + [f"regions/{r}" for r in setup["gefs_v12"][1]]
    for mo in pd.period_range(pd.Timestamp(start), pd.Timestamp(end), freq="M"):
        if all((OUT / n / f"{mo}.csv.gz").exists() for n in names):
            continue
        if (time.time() - t0) / 60 > MAX_MIN:
            print("time budget reached before", mo, flush=True); break
        inits = pd.date_range(max(mo.start_time, pd.Timestamp(start)), min(mo.end_time.normalize(), pd.Timestamp(end)),
                              freq="D")
        tm = time.time()

        def run(d):
            M = V12 if d >= V12_FROM else V11
            idx, W = setup[M.name]
            try:
                return d, one_init(d, M, idx, W)
            except Exception as e:
                print("  FAILED", d.date(), str(e)[:200], flush=True)
                return d, None
        with ThreadPoolExecutor(THREADS) as ex:
            res = list(ex.map(run, inits))
        ok = [(d, r) for d, r in res if r is not None]
        miss = [str(d.date()) for d, r in res if r is None]
        if not ok:
            print(mo, "no runs", flush=True); continue
        for p in pts.point:
            write(OUT / "points" / p / f"{mo}.csv.gz", pd.concat([r[0][p] for _, r in ok]))
        for rg in setup["gefs_v12"][1]:
            write(OUT / "regions" / rg / f"{mo}.csv.gz", pd.concat([r[1][rg] for _, r in ok if rg in r[1]]))
        print(f"{mo}: {len(ok)} runs ({', '.join(sorted({r[0][pts.point[0]].model.iloc[0] for _, r in ok}))}), "
              f"missing {miss or 'none'}, {time.time() - tm:.0f} s (total {(time.time() - t0) / 60:.0f} min)", flush=True)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] != "history":
        sys.exit(__doc__)
    st = a[a.index("--start") + 1] if "--start" in a else "2020-01-01"
    en = a[a.index("--end") + 1] if "--end" in a else "2021-12-31"
    history(st, en)
