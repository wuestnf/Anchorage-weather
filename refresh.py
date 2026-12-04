#!/usr/bin/env python3
"""Fetch the Alaska feeds that browsers can't read directly (no CORS) and write them as small JSON
files for map.html and reports.html. Run by the "Refresh weather data" GitHub Action: python3 refresh.py OUTDIR
Python standard library only. A feed that fails keeps its previous file."""
import json, os, re, sys, time, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

UA = "anchorage-weather-map/1.0 (hobby project hosted on GitHub Pages)"
OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
BBOX = "51,-180,72,-129"


def get(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # network error, 4xx/5xx
            last = e
            time.sleep(2 + 3 * i)
    raise last


def num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def r1(v):
    return None if v is None else round(v, 1)


def jget(url):
    text = get(url)
    return json.loads(text) if text.strip() else []


# ---------------------------------------------------------------- PIREPs (rows match the old Home Assistant sensor)
def pireps():
    rows = []
    for p in jget(f"https://aviationweather.gov/api/data/pirep?bbox={BBOX}&format=json&age=6"):
        lat, lon, t = num(p.get("lat")), num(p.get("lon")), num(p.get("obsTime"))
        if lat is None or lon is None or t is None:
            continue
        raw = str(p.get("rawOb") or "")
        lvl = num(p.get("fltLvl"))
        alt = 0 if p.get("fltLvlType") == "GRND" else int(lvl or 0) * 100
        ice = f"{p.get('icgInt1') or ''} {p.get('icgType1') or ''}".strip()
        turb = f"{p.get('tbInt1') or ''} {p.get('tbType1') or ''}".strip()
        urgent = "UUA" in raw or p.get("pirepType") == "Urgent PIREP"
        rows.append([datetime.fromtimestamp(t, timezone.utc).isoformat(), lat, lon, alt,
                     str(p.get("acType") or ""), raw, ice, turb, urgent])
    return rows


# ---------------------------------------------------------------- METARs (every current Alaska report, newest per station)
def _metar_row(ident, name, lat, lon, t, temp, dewp, wdir, wspd, wgst, vis, ceil, cat, wx, altim, raw):
    return {"id": ident, "name": name or ident, "lat": lat, "lon": lon, "t": int(t), "temp": temp, "dewp": dewp,
            "wdir": wdir, "wspd": wspd, "wgst": wgst, "vis": vis, "ceil": ceil, "cat": cat or None,
            "wx": wx or None, "altim": altim, "raw": raw or ""}


def _in_ak(ident, lat, lon):
    return ident.startswith("P") and lat is not None and lon is not None and lat >= 51 and (lon <= -129 or lon >= 170)


def metars_cache():
    """AWC's cache file holds the latest METAR for every station worldwide (no row limit)."""
    import csv, gzip, io
    req = urllib.request.Request("https://aviationweather.gov/data/cache/metars.cache.csv.gz", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = gzip.decompress(r.read()).decode("utf-8", "replace")
    lines = text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("raw_text,"))
    rd = csv.reader(io.StringIO("\n".join(lines[start:])))
    head = next(rd)
    ix = {h: i for i, h in reversed(list(enumerate(head)))}
    sky = [i for i, h in enumerate(head) if h == "sky_cover"]
    best = {}
    for row in rd:
        g = lambda k: row[ix[k]] if k in ix and ix[k] < len(row) else ""
        ident, lat, lon = g("station_id"), num(g("latitude")), num(g("longitude"))
        if not _in_ak(ident, lat, lon):
            continue
        try:
            t = datetime.strptime(g("observation_time"), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if ident in best and best[ident]["t"] >= t:
            continue
        bases = []
        for i in sky:
            if i + 1 < len(row) and row[i] in ("BKN", "OVC", "OVX") and num(row[i + 1]) is not None:
                bases.append(num(row[i + 1]))
        vv = num(g("vert_vis_ft"))
        ceil = min(bases) if bases else vv
        best[ident] = _metar_row(ident, ident, lat, lon, t, num(g("temp_c")), num(g("dewpoint_c")), num(g("wind_dir_degrees")),
                                 num(g("wind_speed_kt")), num(g("wind_gust_kt")), num(g("visibility_statute_mi").replace("+", "")),
                                 ceil, g("flight_category"), g("wx_string"), num(g("altim_in_hg")), g("raw_text"))
    return best


def metars_api():
    best = {}
    for m in jget(f"https://aviationweather.gov/api/data/metar?bbox={BBOX}&format=json&hours=1.5"):
        ident = str(m.get("icaoId") or "")
        t, lat, lon = num(m.get("obsTime")), num(m.get("lat")), num(m.get("lon"))
        if not _in_ak(ident, lat, lon) or t is None or (ident in best and best[ident]["t"] >= t):
            continue
        vis = m.get("visib")
        vis = num(str(vis).replace("+", "")) if vis is not None else None
        bases = [num(c.get("base")) for c in (m.get("clouds") or [])
                 if c.get("cover") in ("BKN", "OVC", "OVX") and num(c.get("base")) is not None]
        ceil = min(bases) if bases else (num(m.get("vertVis")) * 100 if num(m.get("vertVis")) is not None else None)
        best[ident] = _metar_row(ident, re.sub(r",\s*[A-Z]{2},\s*US$", "", str(m.get("name") or ident)), lat, lon, t,
                                 num(m.get("temp")), num(m.get("dewp")), num(m.get("wdir")), num(m.get("wspd")), num(m.get("wgst")),
                                 vis, ceil, m.get("fltCat"), m.get("wxString"), num(m.get("altim")), str(m.get("rawOb") or ""))
    return best


def metars():
    best = {}
    try:
        best = metars_cache()
        print(f"  metar cache: {len(best)} stations")
    except Exception as e:
        print(f"  metar cache failed: {e}", file=sys.stderr)
    try:
        api = metars_api()          # adds station names and anything the cache missed
        for k, v in api.items():
            if k not in best or v["t"] > best[k]["t"]:
                best[k] = v
            else:
                best[k]["name"] = v["name"]
    except Exception as e:
        print(f"  metar api failed: {e}", file=sys.stderr)
        if not best:
            raise
    return sorted(best.values(), key=lambda r: r["id"])


# ---------------------------------------------------------------- NDBC buoys and coastal stations
def ndbc():
    names = {}
    for s in ET.fromstring(get("https://www.ndbc.noaa.gov/activestations.xml")).iter("station"):
        names[s.get("id", "").upper()] = (s.get("name") or "", s.get("type") or "")
    lines = [l for l in get("https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt").splitlines() if l.strip()]
    head = lines[0].lstrip("#").split()
    rows, now = [], time.time()
    for l in lines:
        if l.startswith("#"):
            continue
        f = dict(zip(head, l.split()))
        lat, lon = num(f.get("LAT")), num(f.get("LON"))
        if lat is None or lon is None or lat < 51 or not (-180 <= lon <= -129 or lon >= 170):
            continue
        try:
            t = datetime(int(f["YYYY"]), int(f["MM"]), int(f["DD"]), int(f["hh"]), int(f["mm"]),
                         tzinfo=timezone.utc).timestamp()
        except (KeyError, ValueError):
            continue
        if now - t > 24 * 3600:
            continue
        ms, gs, wh = num(f.get("WSPD")), num(f.get("GST")), num(f.get("WVHT"))
        at, wt = num(f.get("ATMP")), num(f.get("WTMP"))
        row = {
            "id": f["STN"], "name": names.get(f["STN"].upper(), (f["STN"], ""))[0] or f["STN"],
            "lat": lat, "lon": lon, "t": int(t), "wdir": num(f.get("WDIR")),
            "wspd": r1(ms * 1.94384) if ms is not None else None, "gst": r1(gs * 1.94384) if gs is not None else None,
            "wvht": r1(wh * 3.28084) if wh is not None else None, "dpd": num(f.get("DPD")), "mwd": num(f.get("MWD")),
            "atmp": r1(at * 9 / 5 + 32) if at is not None else None,
            "wtmp": r1(wt * 9 / 5 + 32) if wt is not None else None, "pres": num(f.get("PRES")),
        }
        if names.get(f["STN"].upper(), ("", ""))[1] == "dart":
            continue
        if any(row[k] is not None for k in ("wspd", "wvht", "atmp", "wtmp")):
            rows.append(row)
    return rows


# ---------------------------------------------------------------- ridgetop stations (Chugach / Hatcher Pass avalanche centers)
RIDGE = [("anc_hillside", "Glen Alps (Hillside)", 2080, 61.11315, -149.68345), ("peak3", "Peak 3", 3955, 61.1, -149.63),
         ("arctic_valley", "Arctic Valley", None, 61.245, -149.52), ("penguin_peak", "Penguin Peak", 4200, 60.955, -149.395),
         ("seattle", "Seattle Ridge", 2400, 60.795, -149.215), ("sunburst", "Sunburst", 3812, 60.763, -149.165),
         ("sn191", "Summit Lake Ridgetop", 3800, 60.625, -149.505), ("sn190", "Sterling Wye Ridgetop", 3700, 60.525, -149.6),
         ("lostLake", "Lost Lake", 3386, 60.19, -149.39), ("marmot", "Marmot Ridge", 4500, 61.792, -149.215),
         ("hatch", "Hatch Peak", 4561, 61.805, -149.265)]


def ridge():
    rows = []
    for sid, name, elev, lat, lon in RIDGE:
        row = {"id": sid, "name": name, "elev": elev, "lat": lat, "lon": lon, "utc": None, "temp": None,
               "rh": None, "wspd": None, "wdir": None, "gust": None}
        try:
            c = json.loads(get(f"https://www.cnfaic.org/wx/jsonsp.php?siteid={sid}&mobile=false", tries=2))
            lt = (c.get("latest") or {}) if isinstance(c, dict) else {}
            ints = lambda k: None if num(lt.get(k)) is None else int(num(lt.get(k)))
            row.update(utc=lt.get("datetime"), temp=num(lt.get("airtemp")), rh=ints("rh"),
                       wspd=ints("windspd"), wdir=ints("winddir"), gust=ints("windgust"))
        except Exception as e:
            print(f"  ridge {sid}: {e}", file=sys.stderr)
        rows.append(row)
    return rows if any(r["utc"] for r in rows) else []


FEEDS = [("pireps", pireps, True), ("metars", metars, False), ("ndbc", ndbc, False), ("ridge", ridge, False)]


def main():
    os.makedirs(OUT, exist_ok=True)
    ok, failed = [], {}
    for name, fn, empty_ok in FEEDS:
        try:
            rows = fn()
            if not rows and not empty_ok:
                raise RuntimeError("no rows returned")
            with open(os.path.join(OUT, name + ".json"), "w") as fh:
                json.dump({"updated": int(time.time()), "rows": rows}, fh, separators=(",", ":"))
            ok.append(name)
            print(f"{name}: {len(rows)} rows")
        except Exception as e:
            failed[name] = str(e)[:200]
            print(f"{name}: FAILED {e}", file=sys.stderr)
    with open(os.path.join(OUT, "status.json"), "w") as fh:
        json.dump({"updated": int(time.time()), "ok": ok, "failed": failed}, fh)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
