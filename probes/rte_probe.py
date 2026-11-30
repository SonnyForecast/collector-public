"""Probe RTE / French peak-day sources (30 Nov 2026). Prints only status, sizes, column names, row counts and date
ranges (no data values), so the public log shows what each source holds.
    python probes/rte_probe.py
RTE data-portal endpoints are tried only when RTE_CLIENT_B64 (base64 of client_id:client_secret) is set."""
import base64
import io
import os
import zipfile

import requests

UA = {"User-Agent": "collector-public research probe (github.com/SonnyForecast/collector-public)"}


def show(name, url, **kw):
    try:
        r = requests.get(url, headers={**UA, **kw.pop("headers", {})}, timeout=60, **kw)
    except Exception as e:  # noqa: BLE001
        print(f"[{name}] ERROR {type(e).__name__}"); return None
    ct = r.headers.get("content-type", "")
    print(f"[{name}] {r.status_code} {ct[:40]} {len(r.content)} B")
    if r.status_code != 200:
        return None
    b = r.content
    if b[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(b))
        for n in z.namelist():
            raw = z.read(n)
            txt = raw.decode("latin-1", "replace")
            lines = txt.splitlines()
            print(f"   zip member {n}: {len(raw)} B, {len(lines)} lines")
            print("   header:", lines[0][:400] if lines else "")
            print("   first/last first column:", lines[1].split("\t")[0][:30] if len(lines) > 1 else "",
                  "/", lines[-2].split("\t")[0][:30] if len(lines) > 2 else "")
    elif "json" in ct or b[:1] in (b"{", b"["):
        try:
            j = r.json()
        except Exception:  # noqa: BLE001
            print("   not json"); return None
        def keys(o, d=0):
            if d > 3:
                return
            if isinstance(o, dict):
                print("   " + "  " * d + "keys:", list(o)[:25])
                for k in list(o)[:4]:
                    keys(o[k], d + 1)
            elif isinstance(o, list):
                print("   " + "  " * d + f"list[{len(o)}]")
                if o:
                    keys(o[0], d + 1)
        keys(j)
        return j
    else:
        lines = r.text.splitlines()
        print(f"   text {len(lines)} lines; header: {lines[0][:300] if lines else ''}")
        if len(lines) > 2:
            print("   first/last key:", lines[1][:12], "/", lines[-1][:12])
    return r


E = "https://eco2mix.rte-france.com/download/eco2mix/"
for s in ["2017-2018", "2024-2025", "2025-2026", "2026-2027"]:
    show(f"eco2mix tempo {s}", E + f"eCO2mix_RTE_tempo_{s}.zip")
show("eco2mix annual 2024", E + "eCO2mix_RTE_Annuel-Definitif_2024.zip")
show("eco2mix en-cours consolide", E + "eCO2mix_RTE_En-cours-Consolide.zip")
show("eco2mix en-cours TR", E + "eCO2mix_RTE_En-cours-TR.zip")

S = "https://www.services-rte.com/cms/open_data/v1/"
for p in ["tempo?season=2025-2026", "tempoLight", "pp?season=2025-2026", "signalsPP", "pp1pp2"]:
    show(f"services-rte {p}", S + p)

show("jourtempo tempo hist", "https://jourtempo.fr/api/v1/tempo-historique.csv")
show("jourtempo tempo json", "https://jourtempo.fr/api/v1/tempo.json")
for p in ["pp-jours.csv", "pp.json", "pointe.json"]:
    show(f"jourtempo {p}", f"https://jourtempo.fr/api/v1/{p}")
j = show("data.gouv jourtempo org", "https://www.data.gouv.fr/api/1/organizations/jour-tempo/datasets/?page_size=20")
if isinstance(j, dict):
    for d in j.get("data", []):
        print("   dataset:", d.get("title", "")[:90])
        for r in d.get("resources", []):
            print("      resource:", r.get("title", "")[:60], r.get("url", ""), r.get("last_modified", "")[:19])

O = "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/"
show("odre eco2mix cons def", O + "eco2mix-national-cons-def/records?limit=1")
show("odre eco2mix tr", O + "eco2mix-national-tr/records?limit=1&order_by=date_heure%20desc")
for q in ["tempo", "pointe", "signal", "prevision"]:
    j = show(f"odre catalog {q}", "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets?limit=20&where=" +
             requests.utils.quote(f'search("{q}")'))
    if isinstance(j, dict):
        for d in j.get("results", []):
            print("   ", d.get("dataset_id"))

tok = os.environ.get("RTE_CLIENT_B64", "").strip()
if not tok:
    print("RTE_CLIENT_B64 not set: data-portal API not probed")
else:
    r = requests.post("https://digital.iservices.rte-france.com/token/oauth/",
                      headers={"Authorization": f"Basic {tok}", "Content-Type": "application/x-www-form-urlencoded"},
                      timeout=60)
    print("[oauth]", r.status_code)
    if r.ok:
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        A = "https://digital.iservices.rte-france.com/open_api/"
        for name, url in [
            ("signal", A + "signal/v1/signals"),
            ("signal hist", A + "signal/v1/signals?start_date=2025-12-01T00:00:00%2B01:00&end_date=2025-12-31T00:00:00%2B01:00"),
            ("tempo", A + "tempo_like_supply_contract/v1/tempo_like_calendars?start_date=2025-12-01T00:00:00%2B01:00&end_date=2026-01-01T00:00:00%2B01:00"),
            ("short_term D-2", A + "consumption/v1/short_term?type=D-2&start_date=2025-12-01T00:00:00%2B01:00&end_date=2025-12-03T00:00:00%2B01:00"),
            ("short_term D-1", A + "consumption/v1/short_term?type=D-1&start_date=2025-12-01T00:00:00%2B01:00&end_date=2025-12-03T00:00:00%2B01:00"),
        ]:
            show(f"api {name}", url, headers=h)
