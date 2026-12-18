#!/usr/bin/env python3
"""Probe official open-data sources for the PV multi-weather test (18 Dec 2026): Meteo-France ARPEGE Europe 0.1
(file names, packages, fields), ItaliaMeteo MeteoHub ICON-2I (dataset id, open-data file names, licence page) and
KNMI HARMONIE-AROME Europe (file listing; needs secret KNMI_API_KEY). Public log: names, counts, sizes and status only,
never data values."""
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone

import requests

UA = {"User-Agent": "collector-public/pv-weather-probe (research)"}
S = requests.Session()
D = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")


def mf():
    base = "https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net"
    for pkg in ("SP1", "SP2"):
        pre = f"pnt/{D}T00:00:00Z/arpege/01/{pkg}/"
        r = S.get(base + "/", params={"list-type": "2", "prefix": pre}, headers=UA, timeout=60)
        keys = re.findall(r"<Key>([^<]+)</Key>", r.text) if r.ok else []
        sizes = re.findall(r"<Size>(\d+)</Size>", r.text) if r.ok else []
        print(f"ARPEGE {pkg}: HTTP {r.status_code}, {len(keys)} files")
        for k, z in list(zip(keys, sizes))[:12]:
            print(f"  {k.rsplit('/', 1)[-1]}  {int(z) / 1e6:.0f} MB")
        if keys:
            import eccodes
            r = S.get(f"{base}/{keys[0]}", headers=UA, timeout=600)
            seen = {}
            with tempfile.NamedTemporaryFile(suffix=".grib2") as tf:
                tf.write(r.content); tf.flush()
                with open(tf.name, "rb") as fh:
                    while (h := eccodes.codes_grib_new_from_file(fh)) is not None:
                        seen.setdefault(eccodes.codes_get(h, "shortName"), set()).add(eccodes.codes_get(h, "endStep"))
                        grid = eccodes.codes_get(h, "gridType")
                        eccodes.codes_release(h)
            print(f"  first file fields ({grid}): " + ", ".join(f"{k}[{min(v)}-{max(v)}]" for k, v in sorted(seen.items())))


def meteohub():
    base = "https://meteohub.agenziaitaliameteo.it"
    r = S.get(f"{base}/api/datasets", headers=UA, timeout=60)
    print(f"MeteoHub datasets: HTTP {r.status_code}")
    ids = []
    try:
        js = r.json()
        items = js if isinstance(js, list) else js.get("data", js.get("datasets", []))
        for it in items:
            name = str(it.get("name", it.get("title", "")))
            if "icon" in name.lower() or "icon" in str(it.get("id", "")).lower():
                print(f"  id={it.get('id')} name={name} keys={sorted(it)[:12]}")
                ids.append(it.get("id"))
    except ValueError:
        print("  not JSON")
    for i in ids[:4]:
        r = S.get(f"{base}/api/datasets/{i}/opendata", headers=UA, timeout=60)
        try:
            js = r.json()
            items = js if isinstance(js, list) else js.get("data", [])
            print(f"  {i} opendata: HTTP {r.status_code}, {len(items)} bundles; first: "
                  + "; ".join(f"{x.get('filename')} {x.get('size', '')}" for x in items[:6]))
            if items:
                print(f"    bundle keys: {sorted(items[0])}")
        except ValueError:
            print(f"  {i} opendata: HTTP {r.status_code}, not JSON")
    r = S.get(f"{base}/nwp/", headers=UA, timeout=60)
    links = re.findall(r'href="([^"?]+)"', r.text) if r.ok else []
    print(f"MeteoHub /nwp/: HTTP {r.status_code}, {len(links)} links: {links[:20]}")
    for l in [x for x in links if "icon" in x.lower()][:2]:
        r2 = S.get(f"{base}/nwp/{l.lstrip('/').split('nwp/')[-1]}", headers=UA, timeout=60)
        sub = re.findall(r'href="([^"?]+)"', r2.text) if r2.ok else []
        print(f"  {l}: HTTP {r2.status_code}, {len(sub)} links: {sub[:25]}")
    d = f"{base}/nwp/ICON-2I_SURFACE_PRESSURE_LEVELS"
    r = S.get(f"{d}/", headers=UA, timeout=60)
    runs = sorted(x.strip("/") for x in re.findall(r'href="(\d{10}/)"', r.text))
    if runs:
        r2 = S.get(f"{d}/{runs[-2]}/", headers=UA, timeout=60)
        files = re.findall(r'href="([^"?]+)"', r2.text)
        sub = [x for x in files if x.endswith("/") and x != "../"]
        if sub:
            r4 = S.get(f"{d}/{runs[-2]}/{sub[0]}", headers=UA, timeout=60)
            print(f"  {sub[0]}: {re.findall(r'href=\"([^\"?]+)\"', r4.text)[:30]}")
            print("  raw listing tail: " + " | ".join(l.strip()[:120] for l in r4.text.splitlines()[-6:]))
        sizes = re.findall(r"(\d+(?:\.\d+)?[KMG]?)\s*$", r2.text, re.M)
        print(f"  run {runs[-2]}: {len(files)} files; first 40: {files[:40]}")
        print(f"  size column sample: {sizes[:10]}")
        r3 = S.get(f"{d}/ICON_2I_shortname_parameter_index.txt", headers=UA, timeout=60)
        print("  parameter index (lines with rad/glob/sw/t_2m/u_10/clct):")
        for ln in r3.text.splitlines():
            if re.search(r"(?i)rad|glob|swdown|asob|aswdir|aswdifd|t_2m|2t|u_10|10u|clct", ln):
                print("    " + ln[:140])
    r = S.get(f"{base}/app/license", headers=UA, timeout=60)
    t = r.text if r.ok else ""
    print(f"MeteoHub licence page: HTTP {r.status_code}, mentions CC BY 4.0: {'CC BY 4.0' in t or 'CC-BY 4.0' in t or 'by/4.0' in t}")


def knmi():
    key = os.environ.get("KNMI_API_KEY")
    if not key:
        print("KNMI: no KNMI_API_KEY secret, skipped"); return
    u = "https://api.dataplatform.knmi.nl/open-data/v1/datasets/harmonie_arome_cy43_p3/versions/1.0/files"
    r = S.get(u, headers={"Authorization": key, **UA}, params={"maxKeys": 20, "orderBy": "created", "sorting": "desc"}, timeout=60)
    print(f"KNMI p3 files: HTTP {r.status_code}")
    if r.ok:
        for f in r.json().get("files", [])[:12]:
            print(f"  {f.get('filename')}  {f.get('size', 0) / 1e6:.0f} MB  {f.get('created')}")


for fn in (meteohub, knmi):
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - a probe reports and goes on
        print(f"{fn.__name__}: {type(e).__name__}")
