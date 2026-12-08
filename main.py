"""Weather Station Dashboard: Flask entry point.

Run locally:   python main.py            (Flask dev server)
In Docker:     gunicorn main:app         (1 worker: it owns the DuckDB store)
"""
import os
import threading

from flask import Flask, abort, jsonify, render_template

from db import RANGES, SCOPES, Store

app = Flask(__name__)
app.json.sort_keys = False   # keep report order as built
store = Store()
store.refresh()   # initial (or incremental, with a persisted DB) load
store.warm()
threading.Thread(target=store.watch, daemon=True, name="wx-watch").start()


@app.after_request
def no_store(resp):
    # Data changes every minute; nginx/browsers must not serve stale JSON.
    if resp.mimetype == "application/json":
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def index():
    return render_template("index.html", ranges=list(RANGES), scopes=list(SCOPES))


@app.get("/api/current")
def current():
    return jsonify(version=store.version, stations=store.current())


@app.get("/api/charts/<rng>")
def charts(rng):
    if rng not in RANGES:
        abort(404)
    return jsonify(store.charts(rng))


@app.get("/api/extremes/<scope>")
def extremes(scope):
    if scope not in SCOPES:
        abort(404)
    return jsonify(store.extremes(scope))


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": store.version, "stations": store.stations}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), threaded=True)
