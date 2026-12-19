"""AEMET HARMONIE-AROME download: GeoTIFF metadata per field code (thread "Test a multi-weather TSFM ensemble for PV",
19 Dec 2026). Public log: dtype, nodata, colour table yes/no, tag NAMES and unit/scale tags, distinct-value counts only;
no data values."""
import io
import re
import tarfile
import tempfile

import numpy as np
import rasterio
import requests

r = requests.get("https://www.aemet.es/es/api-eltiempo/modelos/download/harmonie/pb",
                 headers={"User-Agent": "collector-public probe (research)"}, timeout=600)
print(f"download: HTTP {r.status_code}, {len(r.content) / 1e6:.1f} MB")
tf = tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz")
seen = set()
for m in tf.getmembers():
    if not m.isfile():
        continue
    code = re.sub(r"[0-9]{6,}", "#", m.name.rsplit("/", 1)[-1])
    if code in seen:
        continue
    seen.add(code)
    with tempfile.NamedTemporaryFile(suffix=".tif") as f:
        f.write(tf.extractfile(m).read()); f.flush()
        with rasterio.open(f.name) as ds:
            a = ds.read(1)
            try:
                cmap = bool(ds.colormap(1))
            except ValueError:
                cmap = False
            tags = ds.tags()
            btags = ds.tags(1)
            unit_tags = {k: v for k, v in {**tags, **btags}.items()
                         if re.search(r"unit|scale|offset|desc|name|param|level|element|comment", k, re.I)}
            print(f"{m.name}: dtype {ds.dtypes[0]}, bands {ds.count}, nodata {ds.nodata}, colormap {cmap}, "
                  f"colorinterp {[c.name for c in ds.colorinterp]}, scales {ds.scales}, offsets {ds.offsets}, "
                  f"units {ds.units}, desc {ds.descriptions}, distinct values {len(np.unique(a))}, "
                  f"tag names {sorted(tags)[:15]} band tag names {sorted(btags)[:15]}")
            print(f"   unit-like tags: {dict(list(unit_tags.items())[:8])}")
print(f"{len(seen)} file patterns")
