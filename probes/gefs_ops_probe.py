#!/usr/bin/env python3
"""Probe the NOAA operational GEFS archive (AWS noaa-gefs-pds) for 2020: which runs exist, file layout, and whether
the fields of the reforecast collector (100 m wind, 2 m temperature, surface short-wave) are in the control files.
GEFS v11 until 22 Sep 2020, GEFSv12 from 23 Sep 2020."""
import re
import requests

B = "https://noaa-gefs-pds.s3.amazonaws.com"
S = requests.Session()


def ls(prefix):
    r = S.get(B, params={"list-type": "2", "prefix": prefix, "delimiter": "/"}, timeout=60)
    return re.findall(r"<Prefix>([^<]+)</Prefix>", r.text)[1:], re.findall(r"<Key>([^<]+)</Key>", r.text)


for day in ["20200101", "20200601", "20200922", "20200923", "20201015", "20210301"]:
    pre, keys = ls(f"gefs.{day}/00/")
    print("==", day, "dirs", pre[:12], "keys", len(keys), keys[:5], flush=True)
    for d in pre:
        sub, k2 = ls(d)
        print("   ", d, "subdirs", sub[:8], "n", len(k2), [x for x in k2 if "c00" in x and ("f048" in x or "f48" in x)][:6])
        for s in sub:
            _, k3 = ls(s)
            cand = [x for x in k3 if "c00" in x and re.search(r"f0?48(\.idx)?$", x)]
            print("      ", s, len(k3), cand[:6])
            for c in [x for x in cand if x.endswith(".idx")][:2]:
                txt = S.get(f"{B}/{c}", timeout=60).text
                hits = [l for l in txt.splitlines() if re.search(r"UGRD:100 m|VGRD:100 m|TMP:2 m|DSWRF:surface|UGRD:10 m", l)]
                print("         ", c, "->", hits[:8], flush=True)
