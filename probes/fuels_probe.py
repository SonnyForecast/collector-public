#!/usr/bin/env python3
"""Probe free daily fuel price history (5 Dec 2026, multizone step 2: gas per hub, coal; user 5 Dec 10:04 UTC).
Prints only counts, date ranges and field names (public logs: no values, no response bodies).
  THE   Trading Hub Europe XML interface, final imbalance prices / reference prices (datenservice.tradinghub.eu)
  TTF   Yahoo Finance chart API, ICE Dutch TTF front month (TTF=F)
  API2  Yahoo Finance chart API, Rotterdam coal front month (MTF=F)"""
import xml.etree.ElementTree as ET

import requests

UA = {"User-Agent": "hpfc-data-archiver/0.1 (personal research; github.com/SonnyForecast/collector-public)"}


def the():
    u = "https://datenservice.tradinghub.eu/XmlInterface/getXML.ashx"
    for p in ({"ReportId": "PricesEnergyImbalance", "Start": "01-10-2021", "End": "31-10-2021"},
              {"ReportId": "PricesEnergyImbalance", "Start": "01-05-2026", "End": "30-11-2026"},
              {"ReportId": "PricesEnergyImbalance"}):
        try:
            r = requests.get(u, params=p, headers=UA, timeout=120)
            print("THE", p.get("Start", "all"), "status", r.status_code, "bytes", len(r.content), flush=True)
            if r.status_code != 200:
                continue
            root = ET.fromstring(r.content)
            recs = [e for e in root.iter() if len(e) and all(not len(c) for c in e)]
            tags = sorted({c.tag for e in recs[:5] for c in e})
            print("  root", root.tag, "records", len(recs), "fields", tags, flush=True)
            dates = [c.text for e in recs for c in e if "date" in c.tag.lower() or "gastag" in c.tag.lower()]
            if dates:
                print("  first", min(dates)[:19], "last", max(dates)[:19], flush=True)
        except requests.exceptions.SSLError as e:
            print("THE SSL error:", str(e)[-160:], flush=True)
        except Exception as e:
            print("THE error", type(e).__name__, flush=True)


def yahoo(sym):
    u = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
    try:
        import datetime as dt
        ts, closes = [], []
        for y in range(2017, 2027):            # range=max is weekly / monthly; daily needs period1 / period2
            p1 = int(dt.datetime(y, 1, 1).timestamp()); p2 = int(dt.datetime(y + 1, 1, 1).timestamp())
            r = requests.get(u, params={"period1": p1, "period2": p2, "interval": "1d"},
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            if r.status_code != 200:
                print(sym, y, "status", r.status_code, flush=True); continue
            res = r.json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            ts += res.get("timestamp") or []; closes += q.get("close", [])
        print(sym, "daily", flush=True)
        if ts:
            n = sum(v is not None for v in closes)
            f = lambda t: dt.datetime.utcfromtimestamp(t).strftime("%Y-%m-%d")
            print(f"  rows {len(ts)} with close {n}, first {f(ts[0])}, last {f(ts[-1])}, currency "
                  f"{res['meta'].get('currency')}, fields {sorted(q)}", flush=True)
            yrs = {}
            for t in ts:
                yrs[f(t)[:4]] = yrs.get(f(t)[:4], 0) + 1
            print("  rows per year", yrs, flush=True)
    except Exception as e:
        print(sym, "error", type(e).__name__, flush=True)


if __name__ == "__main__":
    the()
    for s in ("TTF=F", "MTF=F"):
        yahoo(s)
