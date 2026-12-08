"""DuckDB store over the raw NDJSON files (schema-on-read, incrementally).

The sync container writes one file per station per local day. This module
keeps a compact, typed, de-duplicated DuckDB table of only the columns the
dashboard uses, re-reading a file only when its size changes (normally just
the two "today" files, once a minute). A small manifest table makes restarts
incremental too. All chart and report queries run against that table.
"""
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import duckdb

DATA_DIR = os.environ.get("WX_DATA_DIR", "/data")
DB_PATH = os.environ.get("WX_DB_PATH", ":memory:")
FILE_RE = re.compile(r"(\d{8})\.txt$")

# Chart ranges: (look-back, bucket width). Each gives roughly 700-1500
# points per station, so every range draws equally fast.
RANGES = {
    "day":   (timedelta(days=1),   "1 minute"),
    "week":  (timedelta(days=7),   "10 minutes"),
    "month": (timedelta(days=30),  "1 hour"),
    "year":  (timedelta(days=365), "1 day"),
}
SCOPES = {"day": 1, "week": 7, "month": 30, "year": 365, "all": None}

SCHEMA = """
CREATE TABLE IF NOT EXISTS wx (
    station VARCHAR, day DATE,
    ts TIMESTAMP,          -- station-local wall-clock time (for display/buckets)
    utc TIMESTAMP,         -- same instant in UTC (for 'last N days' filters)
    t_avg REAL, t_min REAL, t_max REAL,
    w_avg REAL, w_max REAL, dir REAL,
    lux REAL, rain REAL, hum REAL, pres REAL
);
CREATE TABLE IF NOT EXISTS files (station VARCHAR, day DATE, size BIGINT);
-- Hourly rollup, rebuilt only for the days that changed. Long-range charts
-- and every extremes report read this (~9k rows/station/year) instead of
-- the minute table (~525k rows/station/year). Sums + counts are kept so
-- daily/monthly means stay exact; *_at columns keep the minute of a record.
CREATE TABLE IF NOT EXISTS hourly (
    station VARCHAR, day DATE, hr TIMESTAMP, utc TIMESTAMP, n INTEGER,
    first_ts TIMESTAMP, last_ts TIMESTAMP,
    t_sum DOUBLE, t_n INTEGER,
    t_min REAL, t_min_at TIMESTAMP, t_max REAL, t_max_at TIMESTAMP,
    w_sum DOUBLE, w_n INTEGER, w_avg_max REAL, w_avg_max_at TIMESTAMP,
    w_max REAL, w_max_at TIMESTAMP, w_max_dir REAL,
    lux_sum DOUBLE, lux_n INTEGER,
    rain DOUBLE, rain_max REAL, rain_max_at TIMESTAMP
);
"""

ROLLUP = """
INSERT INTO hourly
SELECT station, day, date_trunc('hour', ts) AS hr, min(utc), count(*),
    min(ts), max(ts),
    sum(t_avg), count(t_avg),
    min(t_min), arg_min(ts, t_min), max(t_max), arg_max(ts, t_max),
    sum(w_avg), count(w_avg), max(w_avg), arg_max(ts, w_avg),
    max(w_max), arg_max(ts, w_max), arg_max(dir, w_max),
    sum(lux), count(lux),
    sum(rain), max(rain), arg_max(ts, rain)
FROM wx SEMI JOIN chg USING (station, day)
GROUP BY station, day, hr
"""

# Typed projection of the raw JSON, with cleaning:
#  - only these keys are parsed; duplicate readings (stations sometimes
#    resend a minute) are dropped, one row per (station, timestamp+offset)
#  - values outside physical sensor limits become NULL (dir -1 = no reading)
#  - rain comes in 0.012 in gauge tips; across the full history the count
#    per minute decays smoothly from 1 to 7 tips, then jumps to isolated
#    bursts (67-119 tips, plus a counter overflow): > 0.1 in/min is a glitch
#  - spikes are dropped by comparing each minute with the median of the
#    11 minutes around it (robust to back-to-back spikes): a gust > 4x that
#    median + 15 mph (seen: 70-76 mph bursts between ~1 mph minutes; that
#    minute's average is corrupted too), or a temperature > 8 °F off it
LOAD = """
INSERT INTO wx
WITH raw AS (
    SELECT DISTINCT ON (station, dt) *,
        strptime(substr(dt, 1, 19), '%Y-%m-%dT%H:%M:%S') AS ts,
        ts - to_minutes(
            (CASE WHEN substr(dt, 20, 1) = '-' THEN -1 ELSE 1 END)
            * (substr(dt, 21, 2)::INT * 60 + substr(dt, 23, 2)::INT)) AS utc
    FROM (
        SELECT *,
            string_split(replace(filename, chr(92), '/'), '/')[-2] AS station,
            strptime(regexp_extract(filename, '(\\d{8})\\.txt$', 1), '%Y%m%d')::DATE AS day
        FROM read_json($files, format = 'newline_delimited', filename = true,
            ignore_errors = true, columns = {
                dt: 'VARCHAR',
                temps_avg_f: 'DOUBLE', temps_min_f: 'DOUBLE', temps_max_f: 'DOUBLE',
                vel_avg_mph: 'DOUBLE', vel_max_mph: 'DOUBLE', dir_avg_deg: 'DOUBLE',
                lux_avg_lx: 'DOUBLE', rain_inc_in: 'DOUBLE',
                hum_avg_pct: 'DOUBLE', pres_avg_pa: 'DOUBLE'})
        WHERE dt IS NOT NULL AND length(dt) >= 24
    )
),
lim AS (
    SELECT station, day, ts, utc,
        CASE WHEN temps_avg_f BETWEEN -40 AND 130 THEN temps_avg_f END AS t,
        CASE WHEN temps_min_f BETWEEN -40 AND 130 THEN temps_min_f END AS tmin,
        CASE WHEN temps_max_f BETWEEN -40 AND 130 THEN temps_max_f END AS tmax,
        CASE WHEN vel_avg_mph BETWEEN 0 AND 150 THEN vel_avg_mph END AS w,
        CASE WHEN vel_max_mph BETWEEN 0 AND 150 THEN vel_max_mph END AS g,
        CASE WHEN dir_avg_deg BETWEEN 0 AND 360 THEN dir_avg_deg % 360 END AS dir,
        CASE WHEN lux_avg_lx BETWEEN 0 AND 200000 THEN lux_avg_lx END AS lux,
        CASE WHEN rain_inc_in BETWEEN 0 AND 0.1 THEN rain_inc_in END AS rain,
        CASE WHEN hum_avg_pct BETWEEN 0 AND 100 THEN hum_avg_pct END AS hum,
        CASE WHEN pres_avg_pa BETWEEN 80000 AND 110000 THEN pres_avg_pa END AS pres
    FROM raw
),
nb AS (
    SELECT *,
        median(g) OVER s AS g_med, median(t) OVER s AS t_med
    FROM lim WINDOW s AS (PARTITION BY station ORDER BY utc
                          ROWS BETWEEN 5 PRECEDING AND 5 FOLLOWING)
),
flag AS (
    SELECT *,
        coalesce(g > 4 * g_med + 15, false) AS g_spike,
        coalesce(abs(t - t_med) > 8, false) AS t_spike
    FROM nb
)
SELECT station, day, ts, utc,
    CASE WHEN NOT t_spike THEN t END,
    CASE WHEN NOT t_spike AND t - tmin <= 10 THEN tmin END,
    CASE WHEN NOT t_spike AND tmax - t <= 10 THEN tmax END,
    CASE WHEN NOT g_spike THEN w END,
    CASE WHEN NOT g_spike THEN g END,
    CASE WHEN NOT g_spike THEN dir END,
    lux, rain, hum, pres
FROM flag
"""

# Bump when cleaning rules change: the derived DB is then rebuilt from files.
SCHEMA_VERSION = 3


class Store:
    def __init__(self):
        self.con = duckdb.connect(DB_PATH, config={
            "threads": os.environ.get("WX_DB_THREADS", "2"),
            "memory_limit": os.environ.get("WX_DB_MEMORY", "512MB"),
            "preserve_insertion_order": "false",
        })
        self.con.execute("CREATE TABLE IF NOT EXISTS meta (version INTEGER)")
        if self.con.execute("SELECT max(version) FROM meta").fetchone()[0] != SCHEMA_VERSION:
            self.con.execute("DROP TABLE IF EXISTS wx; DROP TABLE IF EXISTS files;"
                             "DROP TABLE IF EXISTS hourly; DELETE FROM meta;")
            self.con.execute("INSERT INTO meta VALUES (?)", [SCHEMA_VERSION])
        self.con.execute(SCHEMA)
        self.write_lock = threading.Lock()
        self.version = 0           # bumped whenever data changes
        self.cache = {}            # (kind, key, version) -> result
        self.stations = []

    # ---------------------------------------------------------------- ingest
    def _scan(self):
        found = {}
        for st in sorted(os.listdir(DATA_DIR)):
            sdir = os.path.join(DATA_DIR, st)
            if not os.path.isdir(sdir):
                continue
            for e in os.scandir(sdir):
                m = FILE_RE.fullmatch(e.name)
                if m:
                    day = datetime.strptime(m.group(1), "%Y%m%d").date()
                    found[(st, day)] = (e.path, e.stat().st_size)
        return found

    def refresh(self):
        """Load new/changed files. Returns the number of files loaded."""
        found = self._scan()
        known = {(s, d): n for s, d, n in
                 self.con.execute("SELECT station, day, size FROM files").fetchall()}
        changed = [k for k, (_, size) in found.items() if known.get(k) != size]
        gone = [k for k in known if k not in found]
        if not changed and not gone:
            if not self.stations:  # restart with an up-to-date manifest
                self.stations = [r[0] for r in self.con.execute(
                    "SELECT DISTINCT station FROM files ORDER BY 1").fetchall()]
            return 0
        with self.write_lock:
            cur = self.con.cursor()
            cur.execute("BEGIN")
            keys = changed + gone
            cur.execute("""CREATE OR REPLACE TEMP TABLE chg AS
                SELECT unnest($s) AS station, unnest($d) AS day, unnest($n) AS size""",
                        {"s": [s for s, _ in keys], "d": [d for _, d in keys],
                         "n": [found[k][1] if k in found else None for k in keys]})
            cur.execute("DELETE FROM wx USING chg WHERE wx.station = chg.station AND wx.day = chg.day")
            cur.execute("DELETE FROM files USING chg WHERE files.station = chg.station AND files.day = chg.day")
            cur.execute("DELETE FROM hourly USING chg WHERE hourly.station = chg.station AND hourly.day = chg.day")
            for chunk in _chunks([k for k in changed if found[k][1] > 0], 200):
                cur.execute(LOAD, {"files": [found[k][0] for k in chunk]})
            cur.execute(ROLLUP)
            cur.execute("INSERT INTO files SELECT * FROM chg WHERE size IS NOT NULL")
            cur.execute("COMMIT")
            self.stations = [r[0] for r in self.con.execute(
                "SELECT DISTINCT station FROM files ORDER BY 1").fetchall()]
            self.version += 1
            self.cache.clear()
        return len(changed)

    def watch(self, interval=5):
        """Background loop: pick up appended data within seconds."""
        while True:
            try:
                if self.refresh():
                    self.warm()
            except Exception as e:  # keep serving the last good data
                print("refresh error:", e, flush=True)
            time.sleep(interval)

    def warm(self):
        """Precompute every view so user requests are served from memory."""
        for r in RANGES:
            self.charts(r)
        for s in SCOPES:
            self.extremes(s)
        self.current()

    # --------------------------------------------------------------- queries
    def _cached(self, kind, key, fn):
        k = (kind, key, self.version)
        if k not in self.cache:
            self.cache[k] = fn()
        return self.cache[k]

    def _q(self, sql, params=None):
        cur = self.con.cursor()
        res = cur.execute(sql, params or {})
        cols = [d[0] for d in res.description]
        return [dict(zip(cols, row)) for row in res.fetchall()]

    def _since(self, days):
        if days is None:
            return datetime(1970, 1, 1)
        return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)

    def current(self):
        """Latest reading per station plus today's rain."""
        def run():
            rows = self._q("""
                SELECT station, arg_max(ts, utc) AS ts, max(utc) AS utc,
                       arg_max(t_avg, utc) AS temp, arg_max(w_avg, utc) AS wind,
                       arg_max(w_max, utc) AS gust, arg_max(dir, utc) AS dir,
                       arg_max(hum, utc) AS hum, arg_max(pres, utc) AS pres,
                       arg_max(lux, utc) AS lux, arg_max(day, utc) AS today
                FROM wx WHERE utc >= $since GROUP BY station ORDER BY station
            """, {"since": self._since(2)})
            rain = {(r["station"], r["day"]): r["rain"] for r in self._q(
                "SELECT station, day, sum(rain) AS rain FROM hourly WHERE utc >= $since GROUP BY ALL",
                {"since": self._since(2)})}
            for r in rows:
                r["rain_today"] = round(rain.get((r["station"], r.pop("today")), 0) or 0, 2)
                r["ts"] = r["ts"].strftime("%Y-%m-%d %H:%M")
                r["utc"] = r["utc"].strftime("%Y-%m-%dT%H:%M:%SZ")
                for k in ("temp", "wind", "gust", "hum", "lux"):
                    r[k] = _r(r[k], 1)
            return rows
        return self._cached("current", None, run)

    def charts(self, rng):
        span, bucket = RANGES[rng]

        def run():
            p = {"since": datetime.now(timezone.utc).replace(tzinfo=None) - span}
            if rng in ("day", "week"):   # minute table, small window
                sql = f"""
                    SELECT station, time_bucket(INTERVAL '{bucket}', ts) AS t,
                           avg(t_avg), min(t_min), max(t_max),
                           avg(w_avg), max(w_max), avg(lux), sum(rain)
                    FROM wx WHERE utc >= $since GROUP BY ALL ORDER BY station, t"""
            else:                        # hourly rollup (month) or its daily sum (year)
                t = "hr" if rng == "month" else "day::TIMESTAMP"
                sql = f"""
                    SELECT station, {t} AS t,
                           sum(t_sum) / nullif(sum(t_n), 0), min(t_min), max(t_max),
                           sum(w_sum) / nullif(sum(w_n), 0), max(w_max),
                           sum(lux_sum) / nullif(sum(lux_n), 0), sum(rain)
                    FROM hourly WHERE utc >= $since GROUP BY ALL ORDER BY station, t"""
            rows = self.con.cursor().execute(sql, p).fetchall()
            step = _seconds(bucket)
            keys = ("t", "temp", "tmin", "tmax", "wind", "gust", "lux", "rain")
            series = {s: {k: [] for k in keys} for s in self.stations}
            prev = {}
            for st, t, *vals in rows:
                s = series.setdefault(st, {k: [] for k in keys})
                # Break lines across outages instead of drawing across them.
                if st in prev and (t - prev[st]).total_seconds() > 2.5 * step:
                    for k in s:
                        s[k].append(None)
                    s["t"][-1] = (prev[st] + timedelta(seconds=step)).strftime("%Y-%m-%d %H:%M")
                prev[st] = t
                s["t"].append(t.strftime("%Y-%m-%d %H:%M"))
                for k, v in zip(keys[1:], vals):
                    s[k].append(_r(v, 3 if k == "rain" else 1))
            # Wind rose: share of minutes per 22.5° sector and speed band.
            rose = self.con.cursor().execute("""
                SELECT station, (floor((dir + 11.25) / 22.5) % 16)::INT AS sector,
                       CASE WHEN w_avg < 2 THEN 0 WHEN w_avg < 5 THEN 1
                            WHEN w_avg < 10 THEN 2 WHEN w_avg < 15 THEN 3 ELSE 4 END AS band,
                       count(*) AS n
                FROM wx WHERE utc >= $since AND dir IS NOT NULL AND w_avg IS NOT NULL
                GROUP BY ALL""", p).fetchall()
            roses = {s: [[0] * 16 for _ in range(5)] for s in series}
            for st, sector, band, n in rose:
                roses.setdefault(st, [[0] * 16 for _ in range(5)])[band][sector] += n
            for st, grid in roses.items():
                tot = sum(map(sum, grid)) or 1
                roses[st] = [[round(100 * n / tot, 2) for n in row] for row in grid]
            return {"range": rng, "bucket": bucket, "series": series, "rose": roses}
        return self._cached("charts", rng, run)

    def extremes(self, scope):
        def run():
            p = {"since": self._since(SCOPES[scope])}
            H = "SELECT * FROM hourly WHERE utc >= $since"
            daily = f"""
                SELECT station, day, sum(n) AS n,
                    sum(t_sum) / nullif(sum(t_n), 0) AS tmean, min(t_min) AS tlo, max(t_max) AS thi,
                    sum(w_sum) / nullif(sum(w_n), 0) AS wmean, max(w_max) AS gust, sum(rain) AS rain
                FROM ({H}) GROUP BY ALL"""
            # Minute-level records, read from the rollup's *_at columns.
            raw = {r["station"]: r for r in self._q(f"""
                SELECT station,
                    max(t_max) AS hi, arg_max(t_max_at, t_max) AS hi_at,
                    min(t_min) AS lo, arg_min(t_min_at, t_min) AS lo_at,
                    max(w_max) AS gust, arg_max(w_max_at, w_max) AS gust_at,
                    arg_max(w_max_dir, w_max) AS gust_dir,
                    max(w_avg_max) AS sust, arg_max(w_avg_max_at, w_avg_max) AS sust_at,
                    max(rain_max) AS burst, arg_max(rain_max_at, rain_max) AS burst_at,
                    sum(rain) AS rain_total, min(first_ts) AS first, max(last_ts) AS last,
                    max(w_sum / nullif(w_n, 0)) FILTER (WHERE n >= 30) AS windy_hr,
                    arg_max(hr, w_sum / nullif(w_n, 0)) FILTER (WHERE n >= 30) AS windy_hr_at,
                    max(rain) AS wet_hr, arg_max(hr, rain) AS wet_hr_at
                FROM ({H}) GROUP BY station""", p)}
            # Day-level means only count days with at least half their minutes.
            day = {r["station"]: r for r in self._q(f"""
                SELECT station,
                    max(tmean) FILTER (WHERE n >= 720) AS hot, arg_max(day, tmean) FILTER (WHERE n >= 720) AS hot_at,
                    min(tmean) FILTER (WHERE n >= 720) AS cold, arg_min(day, tmean) FILTER (WHERE n >= 720) AS cold_at,
                    max(thi - tlo) AS swing, arg_max(day, thi - tlo) AS swing_at,
                    max(wmean) FILTER (WHERE n >= 720) AS windy, arg_max(day, wmean) FILTER (WHERE n >= 720) AS windy_at,
                    -- a day with no gust >= 3 mph is a stuck/iced anemometer, not calm
                    min(wmean) FILTER (WHERE n >= 720 AND gust >= 3) AS calm,
                    arg_min(day, wmean) FILTER (WHERE n >= 720 AND gust >= 3) AS calm_at,
                    max(rain) AS wet, arg_max(day, rain) AS wet_at,
                    count(*) FILTER (WHERE rain >= 0.01) AS rain_days, count(*) AS days
                FROM ({daily}) GROUP BY station""", p)}

            def rec(src, key, at=None, fmt=None, extra=None):
                out = {}
                for st in self.stations:
                    r = src.get(st, {})
                    when = r.get(at) if at else None
                    if key in ("wet", "wet_hr", "burst") and not r.get(key):
                        when = None  # no rain: there is no "wettest" moment
                    out[st] = {"v": _r(r.get(key), 2),
                               "at": when.strftime(fmt) if when is not None else None}
                    if extra and r.get(extra) is not None:
                        out[st]["dir"] = r[extra]
                return out

            D, Hr, M = "%a %b %d, %Y", "%b %d, %Y %H:00", "%b %d, %Y %H:%M"
            reports = [
                {"title": "Temperature records", "unit": "°F", "rows": [
                    {"label": "Highest temperature", "s": rec(raw, "hi", "hi_at", M)},
                    {"label": "Lowest temperature", "s": rec(raw, "lo", "lo_at", M)},
                    {"label": "Hottest day (daily mean)", "s": rec(day, "hot", "hot_at", D)},
                    {"label": "Coldest day (daily mean)", "s": rec(day, "cold", "cold_at", D)},
                    {"label": "Largest daily swing (high − low)", "s": rec(day, "swing", "swing_at", D)},
                ]},
                {"title": "Wind records", "unit": "mph", "rows": [
                    {"label": "Peak gust", "s": rec(raw, "gust", "gust_at", M, "gust_dir")},
                    {"label": "Highest 1-minute average", "s": rec(raw, "sust", "sust_at", M)},
                    {"label": "Windiest hour (hourly mean)", "s": rec(raw, "windy_hr", "windy_hr_at", Hr)},
                    {"label": "Windiest day (daily mean)", "s": rec(day, "windy", "windy_at", D)},
                    {"label": "Calmest day (daily mean)", "s": rec(day, "calm", "calm_at", D)},
                ]},
                {"title": "Rain records", "unit": "in", "rows": [
                    {"label": "Total rainfall", "s": rec(raw, "rain_total")},
                    {"label": "Wettest day", "s": rec(day, "wet", "wet_at", D)},
                    {"label": "Wettest hour", "s": rec(raw, "wet_hr", "wet_hr_at", Hr)},
                    {"label": "Heaviest single minute", "s": rec(raw, "burst", "burst_at", M)},
                    {"label": "Days with ≥ 0.01 in", "unit": "days", "s": rec(day, "rain_days")},
                ]},
            ]
            monthly = self._q(f"""
                SELECT strftime(min(day), '%Y-%m') AS month, station,
                       round(max(thi)::DOUBLE, 1) AS hi, round(min(tlo)::DOUBLE, 1) AS lo,
                       round(max(gust)::DOUBLE, 1) AS gust, round(sum(rain), 2) AS rain,
                       count(*) AS days
                FROM ({daily}) GROUP BY station, date_trunc('month', day)
                ORDER BY month DESC, station""", p)
            top = {}
            for name, col, order in (("Hottest days (high)", "thi", "DESC"),
                                     ("Coldest days (low)", "tlo", "ASC"),
                                     ("Windiest days (peak gust)", "gust", "DESC"),
                                     ("Wettest days", "rain", "DESC")):
                top[name] = [
                    {"station": r["station"], "day": r["day"].strftime(D), "v": _r(r["v"], 2)}
                    for r in self._q(f"""
                        SELECT station, day, {col} AS v FROM ({daily})
                        WHERE {col} IS NOT NULL {"AND rain > 0" if col == "rain" else ""}
                        ORDER BY {col} {order}, day DESC LIMIT 5""", p)]
            coverage = {st: {"first": r["first"].strftime(M), "last": r["last"].strftime(M),
                             "days": day.get(st, {}).get("days")}
                        for st, r in raw.items() if r["first"]}
            return {"scope": scope, "stations": self.stations, "reports": reports,
                    "monthly": monthly, "top": top, "coverage": coverage}
        return self._cached("extremes", scope, run)


def _r(v, nd):
    return None if v is None else round(float(v), nd)


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _seconds(bucket):
    n, unit = bucket.split()
    return int(n) * {"minute": 60, "minutes": 60, "hour": 3600, "hours": 3600,
                     "day": 86400, "days": 86400}[unit]
