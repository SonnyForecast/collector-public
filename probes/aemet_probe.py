#!/usr/bin/env python3
"""Probe AEMET OpenData for numerical-model data (19 Dec 2026, PV multi-weather test): list the API paths of the
OpenAPI specification that look like model / gridded forecast products and try a few. Needs secret AEMET_API_KEY.
Public log: paths, HTTP status, counts and field names only, never the key or data values."""
import json
import os
import re

import requests

KEY = os.environ.get("AEMET_API_KEY", "")
S = requests.Session()
H = {"api_key": KEY, "User-Agent": "collector-public/aemet-probe (research)"}
BASE = "https://opendata.aemet.es/opendata"


def get(url, **kw):
    try:
        return S.get(url, headers=H, timeout=60, **kw)
    except requests.RequestException as e:
        print(f"  {type(e).__name__}")
        return None


if __name__ == "__main__":
    print("key present:", bool(KEY))
    spec = None
    for u in ("https://opendata.aemet.es/AEMET_OpenData_specification.json",
              "https://opendata.aemet.es/opendata/AEMET_OpenData_specification.json",
              "https://opendata.aemet.es/dist/AEMET_OpenData_specification.json"):
        r = get(u)
        print(f"spec {u.rsplit('/', 2)[-2:]}: HTTP {r.status_code if r is not None else '-'}")
        if r is not None and r.ok:
            try:
                spec = r.json(); break
            except ValueError:
                pass
    paths = sorted(spec.get("paths", {})) if spec else []
    print(f"{len(paths)} API paths")
    hit = [p for p in paths if re.search(r"model|harmonie|grib|red|prediccion/especifica|mapas|nwp|maestro", p, re.I)]
    for p in hit:
        print("  ", p)
    tries = [p for p in paths if re.search(r"model|harmonie|grib|nwp", p, re.I) and "{" not in p][:8]
    tries += ["/api/prediccion/especifica/municipio/horaria/28079"]      # Madrid, hourly municipal forecast
    for p in tries:
        r = get(BASE + p)
        if r is None:
            continue
        try:
            js = r.json()
        except ValueError:
            print(f"{p}: HTTP {r.status_code}, not JSON"); continue
        print(f"{p}: HTTP {r.status_code}, estado {js.get('estado')}, descripcion {str(js.get('descripcion'))[:60]}")
        if js.get("datos"):
            d = get(js["datos"])
            if d is not None and d.ok:
                ct = d.headers.get("content-type", "")
                print(f"   datos: HTTP {d.status_code}, {ct}, {len(d.content)} bytes")
                if "json" in ct:
                    x = d.json()
                    x0 = x[0] if isinstance(x, list) and x else x
                    print(f"   keys: {list(x0)[:15] if isinstance(x0, dict) else type(x0).__name__}")
                    try:
                        dia = x0["prediccion"]["dia"][0]
                        print(f"   dia keys: {list(dia)}")
                    except (KeyError, IndexError, TypeError):
                        pass
        if js.get("metadatos"):
            m = get(js["metadatos"])
            if m is not None and m.ok:
                print(f"   metadatos: {m.text[:0]}{len(m.content)} bytes")

    # HARMONIE-AROME on the website (GeoTIFF / GeoJSON downloads of the latest run): list the download links
    for u in ("https://www.aemet.es/es/eltiempo/prediccion/modelosnumericos/harmonie_arome",
              "https://www.aemet.es/es/eltiempo/prediccion/modelosnumericos/harmonie_arome/ayuda",
              "https://www.aemet.es/es/eltiempo/prediccion/modelosnumericos/harmonie_arome?opc1=pen&opc2=nubosidad"):
        r = get(u)
        t = r.text if r is not None and r.ok else ""
        links = sorted(set(re.findall(r'(?:href|src|data-[a-z]+)="([^"]*(?:\.tif|\.geojson|descarg|/harmonie|opc[0-9]=)[^"]*)"', t)))
        print(f"web {u.split('modelosnumericos/')[-1]}: HTTP {r.status_code if r is not None else '-'}, {len(links)} links")
        for l in links[:40]:
            print("   ", l[:160])
        js = sorted(set(re.findall(r'["\'](/[^"\']*(?:tif|geojson|json|harmonie)[^"\']*)["\']', t)))
        for l in js[:20]:
            print("    js:", l[:160])

    # the download links are built in JavaScript: list the page scripts and the URL fragments they hold
    r = get("https://www.aemet.es/es/eltiempo/prediccion/modelosnumericos/harmonie_arome")
    t = r.text if r is not None and r.ok else ""
    srcs = sorted(set(re.findall(r'<script[^>]+src="([^"]+)"', t)))
    print("scripts:", srcs)
    inline = re.findall(r"<script[^>]*>(.*?)</script>", t, re.S)
    for chunk in inline:
        for m in sorted(set(re.findall(r"[\"']([^\"'\s]*(?:tif|geojson|harmonie|/datos/|descarga)[^\"'\s]*)[\"']", chunk)))[:30]:
            print("   inline:", m[:160])
    for s in srcs:
        if not re.search(r"harmonie|modelo|prediccion|mapa|aemet", s, re.I):
            continue
        u = s if s.startswith("http") else "https://www.aemet.es" + s
        x = get(u)
        if x is None or not x.ok:
            continue
        frags = sorted(set(re.findall(r"[\"']([^\"'\s]*(?:\.tif|geojson|/datos/|harmonie|descarga)[^\"'\s]*)[\"']", x.text)))
        print(f"  {s}: {len(x.text)} chars, {len(frags)} fragments")
        for f in frags[:30]:
            print("     ", f[:160])

    x = get("https://www.aemet.es/js/mpb/mpb_modelos.js")
    if x is not None and x.ok:
        for m in re.finditer(r"(ajax|url|\.tif|geotiff|geojson|href|window\.open|\.get\(|fetch\(|descarga_mapa)", x.text, re.I):
            a = max(0, m.start() - 120)
            print("  mpb:", re.sub(r"\s+", " ", x.text[a:m.end() + 160]))
    # inline script snippets mentioning url / ajax
    for chunk in inline:
        for m in re.finditer(r"(ajax|url|\.tif|geojson|ruta|path)", chunk, re.I):
            a = max(0, m.start() - 100)
            print("  inl:", re.sub(r"\s+", " ", chunk[a:m.end() + 140]))

    import io
    import zipfile
    for amb in ("esp", "pb", "penbal", "peninsula", "iberica", "es"):
        u = f"https://www.aemet.es/es/api-eltiempo/modelos/download/harmonie/{amb}"
        r = S.get(u, headers={"User-Agent": H["User-Agent"]}, timeout=600)
        ct = r.headers.get("content-type", "")
        if not r.ok or len(r.content) < 1000:
            print(f"download harmonie/{amb}: HTTP {r.status_code}, {len(r.content)} bytes"); continue
        print(f"download harmonie/{amb}: HTTP {r.status_code}, {ct}, {len(r.content) / 1e6:.1f} MB, "
              f"disposition {r.headers.get('content-disposition', '')[:80]}")
        if r.ok and r.content[:2] == b"\x1f\x8b":
            import tarfile
            tf = tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz")
            names = [m.name for m in tf.getmembers()]
            print(f"   tar: {len(names)} files; first {names[:10]}; last {names[-3:]}")
            print(f"   name patterns: {sorted({re.sub(r'[0-9]', '#', n) for n in names})[:30]}")
        if r.ok and r.content[:2] == b"PK":
            z = zipfile.ZipFile(io.BytesIO(r.content))
            names = z.namelist()
            print(f"   zip: {len(names)} files; first {names[:12]}; last {names[-4:]}")
            kinds = sorted({re.sub(r"[0-9]", "#", n) for n in names})
            print(f"   name patterns: {kinds[:30]}")
