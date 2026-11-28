"""Probe NOAA GEFSv12 reforecast on AWS (noaa-gefs-retrospective): layout, file sizes, .idx files, GRIB contents."""
import re
import sys
import requests
B = "https://noaa-gefs-retrospective.s3.amazonaws.com"
def ls(prefix, delim=True):
    p = {"list-type": "2", "prefix": prefix}
    if delim: p["delimiter"] = "/"
    t = requests.get(B + "/", params=p, timeout=60).text
    keys = re.findall(r"<Key>(.*?)</Key>.*?<Size>(\d+)</Size>", t)
    pre = re.findall(r"<Prefix>(.*?)</Prefix>", t)
    return keys, pre
for p in ("GEFSv12/reforecast/2019/2019010100/", "GEFSv12/reforecast/2019/2019010100/c00/"):
    k, pr = ls(p); print("PREFIX", p, "subdirs", pr[:12], "keys", len(k))
k, _ = ls("GEFSv12/reforecast/2019/2019010100/c00/Days:1-10/", False)
for key, s in k:
    print(f"{int(s)/1e6:8.1f} MB  {key.split('/')[-1]}")
k2, _ = ls("GEFSv12/reforecast/2015/2015060100/c00/Days:1-10/", False)
print("2015 files", len(k2), sum(int(s) for _, s in k2) / 1e6, "MB")
want = [key for key, s in k if any(v in key for v in ("ugrd_hgt", "tmp_2m", "dswrf_sfc")) and key.endswith(".grib2")]
for key in want[:3]:
    print("== GET", key)
    r = requests.get(f"{B}/{key}", timeout=600); open("/tmp/f.grib2", "wb").write(r.content)
    import xarray as xr
    try:
        ds = xr.open_dataset("/tmp/f.grib2", engine="cfgrib", backend_kwargs={"indexpath": ""},
                             filter_by_keys={} )
        print(ds)
    except Exception as e:
        print("cfgrib multi:", str(e)[:300])
        import cfgrib
        for d in cfgrib.open_datasets("/tmp/f.grib2", backend_kwargs={"indexpath": ""}):
            print(d)
