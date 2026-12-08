"""Data container: mirrors the upstream NDJSON logs onto a shared volume.

Live mode (default): exactly one HTTP request per station per minute. Each
request is a byte-range GET for only the bytes appended since the last poll.
The files on disk are the state: a station's newest local file is its cursor,
and that file's size is the byte offset to resume from.

Seed mode (`python sync.py seed`) is a one-time bootstrap that downloads
past days that are missing locally, newest first, with a fixed delay between
requests. Only the standard library is used (plus tzdata for the zone rules).
"""
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BASE_URL = os.environ.get("WX_BASE_URL", "https://tylerconlon.com/wx/logs").rstrip("/")
STATIONS = os.environ.get("WX_STATIONS", "wx_east_st,wx_waverly").split(",")
DATA_DIR = os.environ.get("WX_DATA_DIR", "/data")
# Upstream files are named by the station's local (US Eastern) date.
TZ = ZoneInfo(os.environ.get("WX_TZ", "America/New_York"))
# A day's file is treated as finished only this long after local midnight,
# so a late 23:59 reading is not missed.
GRACE = timedelta(minutes=3)
# Upstream appends a few seconds after each minute; poll just after.
POLL_SECOND = int(os.environ.get("WX_POLL_SECOND", "8"))
UA = {"User-Agent": "wx-dashboard-sync/1.0"}


def log(*a):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def local_today():
    return (datetime.now(TZ) - GRACE).date()


def fname(d: date):
    return d.strftime("%Y%m%d") + ".txt"


def path(station, d):
    return os.path.join(DATA_DIR, station, fname(d))


def fetch(url, offset=0):
    """Returns (status, body). 416 means nothing new; 404 means no file."""
    req = urllib.request.Request(url, headers=dict(UA))
    if offset:
        req.add_header("Range", f"bytes={offset}-")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            if r.status == 200 and offset:  # server ignored the range
                body = body[offset:]
            return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, b""


def append_complete_lines(p, body):
    """Append only whole lines: a reading mid-write is fetched next time."""
    cut = body.rfind(b"\n") + 1
    if cut:
        with open(p, "ab") as f:
            f.write(body[:cut])
    return cut


def newest_local(station):
    d = os.path.join(DATA_DIR, station)
    names = sorted(n for n in os.listdir(d) if re.fullmatch(r"\d{8}\.txt", n))
    return datetime.strptime(names[-1][:8], "%Y%m%d").date() if names else None


def poll(station):
    """One request for one station."""
    today = local_today()
    cur = newest_local(station) or today
    p = path(station, cur)
    offset = os.path.getsize(p) if os.path.exists(p) else 0
    status, body = fetch(f"{BASE_URL}/{station}/{fname(cur)}", offset)
    n = append_complete_lines(p, body) if status in (200, 206) else 0
    if status not in (200, 206, 404, 416):
        log(station, fname(cur), "HTTP", status)
        return
    if cur < today:
        # Past day is now complete: open the next day's file as the cursor.
        # Days the station did not report (404) simply stay empty.
        open(path(station, cur + timedelta(days=1)), "ab").close()
        log(station, fname(cur), f"closed (+{n} B, HTTP {status})")
    elif n:
        log(station, fname(cur), f"+{n} B")


def live():
    log("live sync:", ", ".join(STATIONS), "->", DATA_DIR)
    while True:
        for s in STATIONS:
            try:
                poll(s)
            except Exception as e:  # network blips must not kill the loop
                log(s, "error:", e)
        now = time.time()
        time.sleep(60 - (now % 60) + POLL_SECOND if now % 60 >= POLL_SECOND
                   else POLL_SECOND - now % 60)


def seed(delay, days):
    """Download missing past days, newest first, `delay` s between requests."""
    today = local_today()
    for s in STATIONS:
        status, html = fetch(f"{BASE_URL}/{s}/")
        time.sleep(delay)
        names = sorted(set(re.findall(rb'href="(\d{8})\.txt"', html)), reverse=True)
        todo = [n.decode() for n in names
                if datetime.strptime(n.decode(), "%Y%m%d").date() < today
                and not os.path.exists(os.path.join(DATA_DIR, s, n.decode() + ".txt"))]
        if days:
            cutoff = (today - timedelta(days=days)).strftime("%Y%m%d")
            todo = [n for n in todo if n >= cutoff]
        log(f"seed {s}: {len(todo)} files")
        for i, n in enumerate(todo, 1):
            status, body = fetch(f"{BASE_URL}/{s}/{n}.txt")
            if status == 200:
                tmp = os.path.join(DATA_DIR, s, n + ".part")
                with open(tmp, "wb") as f:
                    f.write(body[: body.rfind(b"\n") + 1])
                os.replace(tmp, os.path.join(DATA_DIR, s, n + ".txt"))
            log(f"seed {s} {n} [{i}/{len(todo)}] HTTP {status} {len(body)} B")
            time.sleep(delay)


if __name__ == "__main__":
    for s in STATIONS:
        os.makedirs(os.path.join(DATA_DIR, s), exist_ok=True)
    if len(sys.argv) > 1 and sys.argv[1] == "seed":
        args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
        seed(float(args.get("--delay", 2)), int(args.get("--days", 0)))
    else:
        live()
