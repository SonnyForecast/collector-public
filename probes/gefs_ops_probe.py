#!/usr/bin/env python3
"""Probe the NOAA operational GEFS archive (AWS noaa-gefs-pds) for 2020: GEFS v11 (to 22 Sep 2020) file layout,
grids, lead steps and whether 100 m wind, 2 m temperature and surface short-wave are in the control files; and the
GEFSv12 lead steps 45-54 h (3-hourly?) for the collector."""
import re
import requests

B = "https://noaa-gefs-pds.s3.amazonaws.com"
S = requests.Session()
PAT = r"UGRD:100 m above|VGRD:100 m above|TMP:2 m above|DSWRF:surface|UGRD:10 m above"


def keys(prefix):
    out, tok = [], None
    while True:
        p = {"list-type": "2", "prefix": prefix}
        if tok:
            p["continuation-token"] = tok
        t = S.get(B, params=p, timeout=60).text
        out += re.findall(r"<Key>([^<]+)</Key>", t)
        m = re.search(r"<NextContinuationToken>([^<]+)<", t)
        if not m:
            return out
        tok = m.group(1)


for day in ["20200101", "20200615"]:
    for sub in ["pgrb2a", "pgrb2b"]:
        k = [x for x in keys(f"gefs.{day}/00/{sub}/gec00") if x.endswith(".idx")]
        leads = sorted(int(re.search(r"f(\d+)\.idx$", x).group(1)) for x in k if re.search(r"f(\d+)\.idx$", x))
        print("==", day, sub, "control idx files", len(k), "leads", leads[:20], "...", leads[-3:], flush=True)
        for f in [x for x in k if re.search(r"f(45|48|51)\.idx$", x)]:
            txt = S.get(f"{B}/{f}", timeout=60).text
            print("  ", f, [l for l in txt.splitlines() if re.search(PAT, l)])
        g = [x for x in k if x.endswith("f48.idx")]
        if g:
            r = S.get(f"{B}/{g[0][:-4]}", headers={"Range": "bytes=0-200"}, timeout=60).content
            print("   grib head bytes", len(r))
    # any 0.5 deg directories in v11?
    print("   other dirs:", sorted({x.split('/')[2] for x in keys(f"gefs.{day}/00/")}), flush=True)
k = [x for x in keys("gefs.20201015/00/atmos/pgrb2bp5/gec00") if x.endswith(".idx")]
print("v12 pgrb2bp5 leads", sorted(int(re.search(r"f(\d+)\.idx$", x).group(1)) for x in k)[:40])
for f in [x for x in keys("gefs.20201015/00/atmos/pgrb2ap5/gec00") if re.search(r"f0(45|51)\.idx$", x)]:
    print("  ", f, [l for l in S.get(f"{B}/{f}", timeout=60).text.splitlines() if re.search(PAT, l)])
