# mountain-stations

A small logger for valley and mountain weather stations around the
Sea-to-Sky / Coast Mountains and the North Cascades. A GitHub Actions
workflow runs `logger.py` every 2 hours (`7 */2 * * *` UTC), merges new
readings into the files under `data/`, and commits only when something
changed. DriveBC is fetched on every run; Environment Canada and SNOTEL
are fetched only when 6 hours have passed since their last fetch, so
they are not hit more often than before. Earlier data is never deleted.

Python 3.9+, standard library only.

## Stations

| id | name | elev (m) | source |
|---|---|---|---|
| lillooet | Lillooet (1114619) | 240 | Environment Canada climate-daily |
| pemberton | Pemberton CS (1086082) | 204 | Environment Canada climate-daily |
| callaghan | Callaghan Valley (1101300) | 884 | Environment Canada climate-daily |
| squamish | Squamish Airport (10476F0) | 54 | Environment Canada climate-daily |
| blowdown | Blowdown Peak (BC_TRAN_26221) | 2320 | Environment Canada swob-realtime (hourly) |
| greatbear | Great Bear (BC_TRAN_25225) | 1710 | Environment Canada swob-realtime (hourly) |
| hartspass | Harts Pass SNOTEL (515:WA:SNTL) | 1978 | USDA NRCS SNOTEL |
| cayoosh | Cayoosh Summit (DriveBC 26224) | 1250 | DriveBC current weather (every 2 h, whole °C) |
| coqsummit | Coquihalla Summit (DriveBC 25221) | 1230 | DriveBC current weather (every 2 h, whole °C) |

Blowdown and Great Bear are part of the BC Ministry of Transportation
network (BC-TRAN), which stopped appearing in swob-realtime after
2026-12-15T23:00Z. They stay in the logger and resume on their own if the
feed comes back. Cayoosh Summit and Coquihalla Summit are the nearest
Ministry highway stations that DriveBC still publishes.

## Files

### `data/stations.json`
The last 60 days for every station, one object:

```json
{"updatedAt": "2026-12-19T22:49:55-08:00",
 "stations": {
   "lillooet": {"name": "Lillooet", "elev": 240,
                "source": "Environment Canada climate-daily",
                "obs": [{"d": "2026-12-18", "max": 8.0, "min": 2.6, "p": 4.2}]}}}
```

`obs` is in date order. Fields by station type (temperatures in °C,
`null` where missing):

- **climate-daily** (lillooet, pemberton, callaghan, squamish):
  `d` local date, `max`, `min`, `p` total precipitation (mm). EC publishes
  these with a lag, so recent days are often `null` at first; a later
  value replaces the `null`.
- **swob-realtime** (blowdown, greatbear): built from the hourly readings,
  grouped by **UTC date** (a UTC date runs 5 pm to 5 pm Vancouver time,
  so it holds one night and the next afternoon). `max`, `min`,
  `n` = number of readings, `complete` = `true` when `n >= 20`.
- **DriveBC** (cayoosh, coqsummit): built the same way as swob, by UTC
  date, from the readings. DriveBC only gives its latest reading and the
  workflow runs every 2 hours, so a day has at most 12 readings and the
  true high or low can fall between them. `complete` = `true` when
  `n >= 18`, or when the day has at least 6 readings including one in the early morning
  (10-15 UTC, 3-8 am Vancouver) and one in the afternoon (19-23 UTC,
  noon-4 pm), the hours that set the low and the high. The newest day
  stays `false` until its 23 UTC reading is in. These stations also carry
  `lat` and `lon`, taken from the DriveBC feed. **DriveBC gives air
  temperature in whole degrees only**, so `max` and `min` are whole
  numbers.
- **SNOTEL** (hartspass): `max`, `min` (converted from °F, 1 decimal),
  `hs` snow depth in whole cm (converted from inches, start-of-day value).

`updatedAt` changes only when the data changed.

### `data/history/<station>.csv`
Full history of the daily records above, one row per date, never trimmed.

### `data/hourly/<station>.csv`
Every reading for the swob (hourly) and DriveBC stations: `ts` (UTC
observation time reported by the source, not the time it was fetched) and
`air_temp` (°C), no duplicates. DriveBC only publishes the latest reading,
so this file gets one row per run, every 2 hours.

### `data/status.json`
Per station: `source`, `ok` (did the last run succeed), `lastAttempt`
(last fetch, used for the 6-hour spacing), `lastSuccess`,
`lastError` and `lastErrorAt`, and `days` (days of data the last run
returned; 0 if it failed). The swob stations also have `readings` (hourly
readings returned), `apiNewest` (newest `date_tm-value` the API returned
this run) and `latestReading` (newest timestamp on file). The DriveBC
stations carry the same fields plus a `note` that DriveBC gives whole
degrees only.

Each run asks the swob feed for the last 48 hours, newest first
(`sortby=-date_tm-value`), following `next` links. If that window is
empty it fetches whatever the feed still has, so `apiNewest` always shows
the station's newest reading. For the swob and DriveBC stations, if `latestReading` is more than 36
hours old, `ok` is `false` and a `stale` note is added: the request worked, but
the station (or the feed) has stopped reporting.

The file is rewritten when the data changed or a source started or stopped
failing, so a run that found nothing new commits nothing; `lastSuccess`
is therefore the last successful run that saved something.

## Failure handling
Each request times out after 60 s and is retried twice with a 30 s wait.
If it still fails, that station is skipped, its old data is kept, and the
error goes into `status.json`. One failing source never stops the others,
and the run still exits successfully.

## Running it by hand

On GitHub: **Actions → Log station readings → Run workflow**. Tick
"Also fetch Environment Canada and SNOTEL now" to skip the 6-hour wait.

Locally, from the repository root:

```sh
python logger.py          # DriveBC, plus EC/SNOTEL if 6 h have passed
python logger.py --all    # fetch everything now
```

Timestamps use America/Vancouver time from Python's time zone database.
On Windows, install it first (`pip install tzdata`), or local runs write
timestamps in UTC instead.

```sh
git add data && git commit -m "Manual update" && git push
```

## Reading the data without signing in

```
https://raw.githubusercontent.com/todddscheerer-bit/mountain-stations/main/data/stations.json
```

Raw files can be cached for up to about 5 minutes after a commit.
