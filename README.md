# mountain-stations

A small logger for valley and mountain weather stations around the
Sea-to-Sky / Coast Mountains and the North Cascades. A GitHub Actions
workflow runs `logger.py` every 6 hours (`17 */6 * * *` UTC), merges new
readings into the files under `data/`, and commits only when something
changed. Earlier data is never deleted.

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
  grouped by **UTC date** (a UTC date runs 5 pm to 5 pm Vancouver time
  in winter, so it holds one night and the next afternoon). `max`, `min`,
  `n` = number of readings, `complete` = `true` when `n >= 20`.
- **SNOTEL** (hartspass): `max`, `min` (converted from °F, 1 decimal),
  `hs` snow depth in whole cm (converted from inches, start-of-day value).

`updatedAt` changes only when the data changed.

### `data/history/<station>.csv`
Full history of the daily records above, one row per date, never trimmed.

### `data/hourly/<station>.csv`
Every hourly reading for the swob stations: `ts` (UTC) and `air_temp`
(°C), no duplicates.

### `data/status.json`
Per station: `source`, `ok` (did the last run succeed), `lastSuccess`,
`lastError` and `lastErrorAt`, and `days` (days of data the last run
returned; 0 if it failed). The swob stations also have `readings` (hourly
readings returned), `apiNewest` (newest `date_tm-value` the API returned
this run) and `latestReading` (newest timestamp on file).

Each run asks the swob feed for the last 48 hours, newest first
(`sortby=-date_tm-value`), following `next` links. If that window is
empty it fetches whatever the feed still has, so `apiNewest` always shows
the station's newest reading. If `latestReading` is more than 36 hours
old, `ok` is `false` and a `stale` note is added: the request worked, but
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

On GitHub: **Actions → Log station readings → Run workflow**.

Locally, from the repository root:

```sh
python logger.py
git add data && git commit -m "Manual update" && git push
```

## Reading the data without signing in

```
https://raw.githubusercontent.com/<user>/mountain-stations/main/data/stations.json
```

Raw files can be cached for up to about 5 minutes after a commit.
