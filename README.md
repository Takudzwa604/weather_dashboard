# Weather Station Dashboard

**Live site:** https://manyikt.clarksonmsda.org

Live dashboard for two weather stations (`wx_east_st`, `wx_waverly`).
Flask + DuckDB backend, Plotly.js frontend, three-container Docker stack
behind nginx with Let's Encrypt (Certbot) TLS.

- **Part 1:** temperature, wind speed, wind direction (wind rose), lux and rain
  for the last day, week, month and year. Every chart shows both stations side by side
  on a shared y-axis.
- **Part 2 (Option B, Extremes):** five reports, each filterable by last day, week,
  month, year or all time:
  1. Temperature records: highest and lowest reading, hottest and coldest day (daily mean), largest daily swing
  2. Wind records: peak gust (with direction), highest 1-minute average, windiest hour, windiest and calmest day
  3. Rain records: total, wettest day, wettest hour, heaviest minute, number of rain days
  4. Top 5 days: hottest, coldest, windiest and wettest
  5. Monthly extremes: high, low, peak gust and rain per month and station

## Screenshots

**Current conditions and temperature** (last day)
![Current conditions and temperature](docs/screenshots/1-current-and-temperature.png)

**Wind speed and wind direction**
![Wind speed and wind rose](docs/screenshots/2-wind-speed-and-direction.png)

**Light and rain**
![Light and rain](docs/screenshots/3-light-and-rain.png)

**Extremes report: temperature, wind and rain records** (all time)
![Extremes records](docs/screenshots/4-extremes-records.png)

**Extremes report: top 5 days and monthly extremes**
![Top 5 days and monthly extremes](docs/screenshots/5-top-days-and-monthly.png)

## Architecture

```
tylerconlon.com/wx/logs ──(1 byte-range GET per station per minute)──▶ data  (sync/sync.py)
                                                                          │ raw NDJSON files
                                                                          ▼  volume: wxdata
browser ◀── HTTPS ── nginx (+certbot) ◀── HTTP ── app (main.py, db.py: Flask + DuckDB)
```

| Container | Role | Dependencies |
|---|---|---|
| `data` | **Files tier.** Mirrors the upstream logs to the `wxdata` volume (schema-on-read source of truth) | Python standard library + `tzdata` |
| `app` | Flask API and page. DuckDB store derived from the files | `flask`, `duckdb`, `gunicorn` |
| `nginx` | TLS termination, HTTP→HTTPS redirect, gzip, reverse proxy, Certbot issue/renew | `nginx:alpine` + `certbot` |

### Why DuckDB

| Option | Verdict |
|---|---|
| Schema-on-read (files only) | Re-parsing about 900 MB of JSON per request is far too slow. The files stay as the source of truth, though. |
| pandas | Large dependency. The full history as DataFrames is several hundred MB of RAM, and every aggregation would be hand-written. |
| MySQL | Needs a server process, a schema, an ETL step and its own container. Row storage is the wrong shape for scan-and-aggregate time series. |
| **DuckDB** | Embedded (one pip package, no server). Reads NDJSON natively. Columnar and vectorised, so `GROUP BY time_bucket` over a year takes milliseconds. Can persist to a single file. |

How the app uses DuckDB:
- **Typed projection.** Only the 11 fields the dashboard needs are parsed, with explicit
  types. Rain gets mis-inferred as an integer when it is mostly 0, so it is declared as
  a double.
- **Cleaning at ingest.** Out-of-range sensor values become NULL (`dir_avg_deg = -1` means "no
  reading"). Duplicate minutes, which the stations sometimes resend, are dropped.
- **Incremental refresh.** A manifest records each file's size. The app re-reads a file only
  when its size changes, which is normally just the two "today" files.
- **Hourly rollup table.** Maintained per changed day. Month and year charts and all the
  extremes reports read about 9k rows per station per year instead of about 525k minute rows.
- **Persistent DB file.** Kept in the `appdb` volume, so a restart only loads what changed.
- **Precomputed responses.** After each refresh every view is computed once and cached, so
  user requests are served from memory.

### Request limit and freshness

- The `data` container makes **exactly one request per station per minute**: an HTTP
  `Range: bytes=<local size>-` GET that returns only the lines appended since the last poll
  (about 600 bytes). It polls at :08 past each minute, just after the stations upload.
- Only whole lines are written. A reading caught mid-write is picked up on the next poll.
- The files on disk are the state: a station's newest file is its cursor, and that file's
  size is the offset. Restarts and outages resume exactly where they stopped. After
  downtime, missed days are fetched one per minute.
- Users never trigger upstream requests. Browsers poll **this** server every 15 s, and the app
  checks the volume every 5 s. A new reading reaches the page about 1 minute after its
  timestamp, which is as fast as the source publishes it.

### Performance (measured: 14 months, 1.2 M rows, synthetic full-size data)

| | Time |
|---|---|
| First load of all files (cold, no DB file yet) | ~6–8 s, once |
| Restart with persisted DB | < 1 s |
| Recompute all views after a new minute arrives | ~0.9 s, in the background |
| Any chart range or extremes report, served | 5–30 ms (gzip: day chart 147 KB → 20 KB) |
| App memory (RSS) | ~180 MB |

## Run locally

```bash
docker compose up -d --build         # https://localhost (self-signed cert)
```

Without Docker: `pip install -r requirements.txt`, then
`WX_DATA_DIR=./data python sync/sync.py` in one shell and
`WX_DATA_DIR=./data python main.py` in another. The page is at http://localhost:8000.

## Deploy to AWS EC2

1. Launch an Ubuntu 24.04 instance (t3.small recommended; t3.micro works). In its security
   group, open ports 22, 80 and 443.
2. Point a DNS A record (for example `wx.yourdomain.com`) at the instance's Elastic IP.
3. Install Docker:
   ```bash
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER && newgrp docker
   ```
4. Copy and unzip the project, then:
   ```bash
   cp .env.example .env      # set DOMAIN and EMAIL
   docker compose up -d --build
   docker compose logs -f nginx   # watch for "certbot: requesting certificate"
   ```
   nginx starts immediately with a temporary certificate, Certbot obtains the real one
   through the HTTP-01 webroot challenge, and nginx reloads. Renewal runs every 12 h inside
   the nginx container.

### Loading history (one-time bootstrap)

The live sync only follows the current day forward. Past days are loaded once with seed
mode, which downloads only files missing locally, newest first, with a delay between requests:

```bash
docker compose run --rm data python sync.py seed --delay 2            # everything
docker compose run --rm data python sync.py seed --days 400 --delay 2 # last ~year only
```

The app picks new files up automatically within seconds.

## Configuration (environment)

| Variable | Default | Used by |
|---|---|---|
| `DOMAIN`, `EMAIL` | `localhost`, empty | nginx / Certbot |
| `WX_STATIONS` | `wx_east_st,wx_waverly` | data |
| `WX_BASE_URL` | `https://tylerconlon.com/wx/logs` | data |
| `WX_DATA_DIR` | `/data` | data, app |
| `WX_DB_PATH` | `/db/wx.duckdb` in Docker, `:memory:` otherwise | app |
| `WX_DB_MEMORY` | `400MB` | app (DuckDB memory limit) |

## Data notes

- Times are station-local wall-clock time (ET), as reported in `dt`. Range filters use UTC,
  derived from the timestamp's offset, so DST changes don't distort "last N days".
- Waverly's outdoor temperature and humidity sensor currently reports `null`. Those panels
  say "No readings in this range" rather than substituting the board temperature.
- Extremes ignore values outside sensor limits. Daily means need at least 12 h of readings,
  so a partial day can't win "hottest day".

## Files

```
main.py              Flask entry point (routes)
db.py                DuckDB store: ingest, rollup, chart and extremes queries, cache
templates/index.html page
static/app.js        Plotly charts and report tables
static/style.css
sync/sync.py         data container: live byte-range sync + one-time seed
sync/Dockerfile, Dockerfile, nginx/*, docker-compose.yml
```

## Packaging the submission

```bash
# from the project folder; the data is not included (it lives in Docker volumes)
zip -r weather-dashboard.zip . -x "*.pyc" "*/__pycache__/*" ".env" "data/*" "*.duckdb*"
```
