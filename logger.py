#!/usr/bin/env python3
"""Mountain weather-station logger.

Fetches recent readings from Environment Canada (daily climate + live SWOB
stations) and the Harts Pass SNOTEL site, merges them into the files under
data/, and never deletes earlier data. Standard library only.

Usage:  python logger.py            (run from the repository root)
"""
import csv
import datetime as dt
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
HISTORY = os.path.join(DATA, "history")
HOURLY = os.path.join(DATA, "hourly")

TIMEOUT = 60          # seconds per HTTP request
RETRIES = 2           # extra attempts after the first one
RETRY_WAIT = 30       # seconds between attempts
KEEP_DAYS = 60        # days of obs kept in stations.json
COMPLETE_N = {"ec_swob": 20, "drivebc": 18}  # readings for a complete UTC day
# DriveBC only gives the latest reading, and the workflow runs every 2 hours,
# so a day has at most 12 readings. A DriveBC day also counts as complete when it has readings
# in both windows that set the day's extremes, even with gaps elsewhere:
# the cold early morning (10-15 UTC, 3-8 am Vancouver) and the warm
# afternoon (19-23 UTC, noon-4 pm Vancouver).
COVER_WINDOWS = {"drivebc": ((10, 15), (19, 23))}
COVER_MIN_N = 6       # and at least this many readings in the day
SLOW_EVERY_H = 6      # EC + SNOTEL are fetched at most every 6 h; DriveBC every run
USER_AGENT = "mountain-stations-logger/1.0"

EC_DAILY = (
    "https://api.weather.gc.ca/collections/climate-daily/items"
    "?CLIMATE_IDENTIFIER={id}&datetime={start}/{end}&f=json&skipGeometry=true"
    "&limit=20&properties=LOCAL_DATE,MIN_TEMPERATURE,MAX_TEMPERATURE,TOTAL_PRECIPITATION"
)
EC_SWOB = (
    "https://api.weather.gc.ca/collections/swob-realtime/items"
    "?msc_id-value={id}&f=json&limit=200&skipGeometry=true"
    "&sortby=-date_tm-value&properties=date_tm-value,air_temp"
)
SWOB_WINDOW_H = 48    # hours of hourly readings requested each run
STALE_H = 36          # latest reading older than this -> station not ok
SNOTEL = (
    "https://wcc.sc.egov.usda.gov/reportGenerator/view_csv/"
    "customMultiTimeSeriesGroupByStationReport/daily/{id}/-14,0/"
    "SNWD::value,TMAX::value,TMIN::value"
)
DRIVEBC = "https://drivebc.ca/api/weather/current/"   # all stations, latest reading
DRIVEBC_NOTE = "DriveBC gives air temperature in whole degrees only"
DRIVEBC_COORDS = {}   # code -> (lat, lon), filled from the feed each run

# station id -> metadata. "kind" decides how it is fetched and stored.
STATIONS = {
    "lillooet":  {"name": "Lillooet", "elev": 240, "kind": "ec_daily", "code": "1114619"},
    "pemberton": {"name": "Pemberton", "elev": 204, "kind": "ec_daily", "code": "1086082"},
    "callaghan": {"name": "Callaghan Valley", "elev": 884, "kind": "ec_daily", "code": "1101300"},
    "squamish":  {"name": "Squamish Airport", "elev": 54, "kind": "ec_daily", "code": "10476F0"},
    "blowdown":  {"name": "Blowdown Peak", "elev": 2320, "kind": "ec_swob", "code": "BC_TRAN_26221"},
    "greatbear": {"name": "Great Bear", "elev": 1710, "kind": "ec_swob", "code": "BC_TRAN_25225"},
    "hartspass": {"name": "Harts Pass SNOTEL", "elev": 1978, "kind": "snotel", "code": "515:WA:SNTL"},
    "cayoosh":   {"name": "Cayoosh Summit", "elev": 1250, "kind": "drivebc", "code": "26224"},
    "coqsummit": {"name": "Coquihalla Summit", "elev": 1230, "kind": "drivebc", "code": "25221"},
}
SOURCE_LABEL = {
    "ec_daily": "Environment Canada climate-daily",
    "ec_swob": "Environment Canada swob-realtime",
    "snotel": "USDA NRCS SNOTEL",
    "drivebc": "DriveBC (BC Ministry of Transportation)",
}
FIELDS = {
    "ec_daily": ["d", "max", "min", "p"],
    "ec_swob": ["d", "max", "min", "n", "complete"],
    "snotel": ["d", "max", "min", "hs"],
    "drivebc": ["d", "max", "min", "n", "complete"],
}
HOURLY_KINDS = ("ec_swob", "drivebc")
SLOW_KINDS = ("ec_daily", "ec_swob", "snotel")


# ---------------------------------------------------------------- time
def vancouver_now():
    """Current time in America/Vancouver, as an aware datetime."""
    utc = dt.datetime.now(dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return utc.astimezone(ZoneInfo("America/Vancouver"))
    except Exception:  # no tz database (e.g. Windows without tzdata)
        # Don't guess BC's clock rules (they have changed); use UTC, which is
        # always correct. `pip install tzdata` gives Vancouver time locally.
        print("note: no time zone database; timestamps in UTC "
              "(pip install tzdata for Vancouver time)", flush=True)
        return utc


def iso(t):
    return t.replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- http
def fetch(url, log):
    last = None
    for attempt in range(RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read().decode("utf-8-sig")
        except Exception as e:  # network error, timeout, HTTP error
            last = e
            log(f"  attempt {attempt + 1} failed: {e}")
            if attempt < RETRIES:
                time.sleep(RETRY_WAIT)
    raise RuntimeError(f"{type(last).__name__}: {last}")


# ---------------------------------------------------------------- files
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_if_changed(path, text):
    """Write text to path only if it differs. Returns True if written."""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


def csv_text(fields, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: "" if r.get(k) is None else r.get(k) for k in fields})
    return buf.getvalue()


def num(v, kind=float):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    try:
        x = float(v)
    except ValueError:
        return None
    return int(round(x)) if kind is int else x


def parse_history_row(row, kind):
    out = {"d": row["d"]}
    for k in FIELDS[kind][1:]:
        v = row.get(k, "")
        if k == "complete":
            out[k] = None if v == "" else v.lower() == "true"
        elif k in ("n", "hs"):
            out[k] = num(v, int)
        else:
            out[k] = num(v)
    return out


def merge_days(old, new):
    """Merge daily records by date. A new non-null value wins; a new null
    never erases an older value. Nothing is ever removed."""
    by_d = {r["d"]: dict(r) for r in old}
    for r in new:
        cur = by_d.setdefault(r["d"], {"d": r["d"]})
        for k, v in r.items():
            if v is not None or k not in cur:
                cur[k] = v
    return [by_d[d] for d in sorted(by_d)]


# ---------------------------------------------------------------- sources
def parse_ec_daily(text):
    out = []
    for f in json.loads(text).get("features", []):
        p = f.get("properties", {})
        d = (p.get("LOCAL_DATE") or "")[:10]
        if not d:
            continue
        out.append({"d": d, "max": num(p.get("MAX_TEMPERATURE")),
                    "min": num(p.get("MIN_TEMPERATURE")),
                    "p": num(p.get("TOTAL_PRECIPITATION"))})
    return out


def fetch_swob(st, log):
    """Fetch the last SWOB_WINDOW_H hours of readings, newest first,
    following 'next' links. If the window is empty, fetch whatever the feed
    still holds for the station so we can report its newest reading."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=SWOB_WINDOW_H))
    base = EC_SWOB.format(id=st["code"])
    readings = swob_pages(base + "&datetime=" + since.strftime("%Y-%m-%dT%H:%M:%SZ") + "/..", log)
    if not readings:
        log(f"  no readings in the last {SWOB_WINDOW_H} h; checking newest in feed")
        readings = swob_pages(base, log)
    return readings


def swob_pages(url, log):
    readings = []
    for _ in range(20):  # page cap
        data = json.loads(fetch(url, log))
        for f in data.get("features", []):
            p = f.get("properties", {})
            ts = p.get("date_tm-value")
            if ts:
                ts = ts.replace(".000Z", "Z")
                readings.append({"ts": ts, "air_temp": num(p.get("air_temp"))})
        nxt = [l["href"] for l in data.get("links", []) if l.get("rel") == "next"]
        if not nxt or not data.get("features"):
            break
        url = nxt[0]
    return readings


def merge_hourly(sid, new):
    path = os.path.join(HOURLY, f"{sid}.csv")
    by_ts = {r["ts"]: {"ts": r["ts"], "air_temp": num(r["air_temp"])} for r in read_csv(path)}
    for r in new:
        if r["air_temp"] is not None or r["ts"] not in by_ts:
            by_ts[r["ts"]] = r
    rows = [by_ts[k] for k in sorted(by_ts)]
    changed = write_if_changed(path, csv_text(["ts", "air_temp"], rows))
    return rows, changed


def daily_from_hourly(rows, complete_n, windows=None):
    days, hours = {}, {}
    for r in rows:
        if r["air_temp"] is None:
            continue
        d = r["ts"][:10]
        days.setdefault(d, []).append(r["air_temp"])
        hours.setdefault(d, set()).add(int(r["ts"][11:13]))

    def complete(d, v):
        if len(v) >= complete_n:
            return True
        if not windows or len(v) < COVER_MIN_N:
            return False
        return all(any(lo <= h <= hi for h in hours[d]) for lo, hi in windows)

    last_d = max(days) if days else None

    def done(d, v):
        # The newest UTC day is still in progress until its last hour is in.
        return complete(d, v) and (d != last_d or len(v) >= complete_n or 23 in hours[d])

    return [{"d": d, "max": max(v), "min": min(v), "n": len(v),
             "complete": done(d, v)} for d, v in sorted(days.items())]


def parse_drivebc(text, code):
    """Return the station's latest reading as [{"ts", "air_temp"}], stamped
    with DriveBC's own observation time (converted to UTC), not fetch time."""
    for s in json.loads(text):
        if str(s.get("code")) != code:
            continue
        issued = s.get("issuedUtc")
        if not issued:
            return []
        t = dt.datetime.fromisoformat(issued)
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        t = t.astimezone(dt.timezone.utc)
        if t > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=10):
            raise ValueError(f"observation time {issued} is in the future")
        coords = (s.get("location") or {}).get("coordinates") or []
        if len(coords) == 2 and None not in coords:
            DRIVEBC_COORDS[code] = (round(float(coords[1]), 5), round(float(coords[0]), 5))
        return [{"ts": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "air_temp": num(s.get("air_temperature"))}]
    raise ValueError(f"station {code} not in DriveBC feed")


def parse_snotel(text):
    lines = [l for l in text.splitlines() if l.strip() and not l.startswith("#")]
    out = []
    for row in csv.reader(lines[1:]):  # first line is the header
        if not row or len(row) < 4:
            continue
        d, snwd, tmax, tmin = row[:4]
        snwd, tmax, tmin = num(snwd), num(tmax), num(tmin)
        out.append({
            "d": d,
            "max": None if tmax is None else round((tmax - 32) * 5 / 9, 1),
            "min": None if tmin is None else round((tmin - 32) * 5 / 9, 1),
            "hs": None if snwd is None else int(round(snwd * 2.54)),
        })
    return out


# ---------------------------------------------------------------- main
def main():
    now = vancouver_now()
    today = now.date()
    log = lambda m: print(m, flush=True)
    force_all = "--all" in sys.argv[1:]
    drivebc_cache = {}

    def drivebc_text():
        # One request serves every DriveBC station; a failure is cached too
        # so it is only retried once per run.
        if "text" not in drivebc_cache:
            try:
                drivebc_cache["text"] = fetch(DRIVEBC, log)
            except Exception as e:
                drivebc_cache["text"] = e
        if isinstance(drivebc_cache["text"], Exception):
            raise drivebc_cache["text"]
        return drivebc_cache["text"]

    def slow_due(prev):
        """EC and SNOTEL run at most every SLOW_EVERY_H hours (with 30 min
        slack for late cron starts), always on --all or if never attempted."""
        last = prev.get("lastAttempt")
        if force_all or not last:
            return True
        age = now - dt.datetime.fromisoformat(last)
        return age >= dt.timedelta(hours=SLOW_EVERY_H) - dt.timedelta(minutes=30)

    status_path = os.path.join(DATA, "status.json")
    old_status = {}
    if os.path.exists(status_path):
        with open(status_path, encoding="utf-8") as f:
            old_status = json.load(f).get("sources", {})

    status, stations_out, data_changed = {}, {}, False
    old_stations_any = {}
    if os.path.exists(os.path.join(DATA, "stations.json")):
        with open(os.path.join(DATA, "stations.json"), encoding="utf-8") as f:
            old_stations_any = json.load(f).get("stations") or {}
    cutoff = (today - dt.timedelta(days=KEEP_DAYS - 1)).isoformat()

    for sid, st in STATIONS.items():
        kind = st["kind"]
        hist_path = os.path.join(HISTORY, f"{sid}.csv")
        history = [parse_history_row(r, kind) for r in read_csv(hist_path)]
        prev = old_status.get(sid, {})
        if kind in SLOW_KINDS and not slow_due(prev):
            log(f"{sid}: skipped, last fetched {prev.get('lastAttempt')} "
                f"(every {SLOW_EVERY_H} h)")
            status[sid] = prev
            stations_out[sid] = {"name": st["name"], "elev": st["elev"],
                                 "source": SOURCE_LABEL[kind],
                                 "obs": [r for r in history if r["d"] >= cutoff]}
            continue
        s = {"source": SOURCE_LABEL[kind], "lastAttempt": iso(now),
             "lastSuccess": prev.get("lastSuccess"),
             "lastError": prev.get("lastError"), "lastErrorAt": prev.get("lastErrorAt"),
             "days": prev.get("days"), "ok": False}
        if kind == "drivebc":
            s["note"] = DRIVEBC_NOTE
        log(f"{sid}: fetching ({SOURCE_LABEL[kind]})")
        try:
            if kind == "ec_daily":
                start = (today - dt.timedelta(days=14)).isoformat()
                new = parse_ec_daily(fetch(EC_DAILY.format(
                    id=st["code"], start=start, end=today.isoformat()), log))
            elif kind in HOURLY_KINDS:
                if kind == "ec_swob":
                    readings = fetch_swob(st, log)
                else:
                    readings = parse_drivebc(drivebc_text(), st["code"])
                rows, ch = merge_hourly(sid, readings)
                data_changed |= ch
                new = daily_from_hourly(rows, COMPLETE_N[kind], COVER_WINDOWS.get(kind))
                api_newest = max((r["ts"] for r in readings), default=None)
                log(f"  newest observation time from source: {api_newest} ({len(readings)} readings)")
                s["readings"] = len(readings)
                s["apiNewest"] = api_newest
                s["latestReading"] = rows[-1]["ts"] if rows else None
                s["days"] = len({r["ts"][:10] for r in readings})
            else:
                new = parse_snotel(fetch(SNOTEL.format(id=st["code"]), log))
            if kind not in HOURLY_KINDS:
                s["days"] = len(new)
            history = merge_days(history, new)
            s["ok"] = True
            s["lastSuccess"] = iso(now)
            log(f"  ok: {s['days']} days returned")
            if kind in HOURLY_KINDS:
                latest = s["latestReading"]
                age_h = None
                if latest:
                    t = dt.datetime.strptime(latest, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
                    age_h = (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 3600
                if age_h is None or age_h > STALE_H:
                    # Fixed wording (no running age) so the note does not
                    # change, and commit, on every run while a station is down.
                    s["ok"] = False
                    s["stale"] = (f"no reading newer than {latest} (over {STALE_H} h old); "
                                  "the feed has nothing newer for this station")
                    log(f"  STALE: latest reading {latest}"
                        + ("" if age_h is None else f", {age_h:.0f} h old"))
        except Exception as e:
            s["days"] = 0
            s["lastError"] = str(e)[:500]
            s["lastErrorAt"] = iso(now)
            log(f"  FAILED, keeping old data: {e}")
        data_changed |= write_if_changed(hist_path, csv_text(FIELDS[kind], history))
        status[sid] = s
        stations_out[sid] = {"name": st["name"], "elev": st["elev"],
                             "source": SOURCE_LABEL[kind],
                             "obs": [r for r in history if r["d"] >= cutoff]}
        if kind == "drivebc":
            ll = DRIVEBC_COORDS.get(st["code"])
            old = (old_stations_any.get(sid) or {})
            lat, lon = ll if ll else (old.get("lat"), old.get("lon"))
            if lat is not None and lon is not None:
                stations_out[sid]["lat"], stations_out[sid]["lon"] = lat, lon

    # stations.json: compare without the timestamp so a run that found
    # nothing new leaves the file (and the repo) untouched.
    st_path = os.path.join(DATA, "stations.json")
    old_stations = None
    if os.path.exists(st_path):
        with open(st_path, encoding="utf-8") as f:
            old_stations = json.load(f).get("stations")
    data_changed |= old_stations != stations_out

    def errors(src):
        # lastAttempt of the 6-hourly sources is included so their clock is
        # saved; DriveBC's (every run) is not, or every run would commit.
        return {k: (v.get("ok"), v.get("lastError"), v.get("stale"),
                    v.get("lastAttempt") if STATIONS[k]["kind"] in SLOW_KINDS else None)
                for k, v in src.items() if k in STATIONS}
    status_changed = errors(old_status) != errors(status)

    if data_changed or status_changed:
        write_if_changed(st_path, json.dumps(
            {"updatedAt": iso(now), "stations": stations_out}, indent=1) + "\n")
        write_if_changed(status_path, json.dumps(
            {"updatedAt": iso(now), "sources": status}, indent=1) + "\n")
        log("data/ updated")
    else:
        log("nothing changed; files left as they were")
    # Exit 0 even if sources failed: failures are recorded in status.json.
    return 0


if __name__ == "__main__":
    sys.exit(main())
