"""Throwaway viewer for the new Garmin scrape. Reads the database read-only; serves course data only.

Run from the repo root:  uv run --project backend python tools/garmin_review/viewer.py
"""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

HERE = Path(__file__).resolve().parent
# garmin-golf is a sibling of this repo
DB_PATH = Path(os.environ.get("GARMIN_DB") or HERE.parents[2] / "garmin-golf" / "data" / "golf.db")
FIELDS = ["id", "lat", "lon", "name", "holes", "address", "city", "is_new"]

app = FastAPI()


def query(sql: str, params: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(f"{DB_PATH.resolve().as_uri()}?mode=ro", uri=True)) as db:
        return db.execute(sql, params).fetchall()


@app.get("/")
def page():
    return FileResponse(HERE / "index.html")


@app.get("/api/regions")
def regions():
    """US states first, then every other country code (US territories are separate codes)."""
    states = query("SELECT state, COUNT(*) FROM courses WHERE country_code = 'US' GROUP BY state ORDER BY state")
    countries = query("SELECT country_code, COUNT(*) FROM courses WHERE country_code != 'US' GROUP BY country_code")
    return {
        "states": [{"state": state, "count": count} for state, count in states],
        "countries": [{"country": code, "count": count} for code, count in countries],
    }


@app.get("/api/points")
def points(country: str, state: str | None = None):
    sql = f"SELECT {', '.join(FIELDS)} FROM courses WHERE country_code = ?"
    params: tuple = (country,)
    if country == "US":
        if state is None:
            raise HTTPException(status_code=422, detail="state is required for US")
        sql += " AND state = ?"
        params += (state,)
    return {"fields": FIELDS, "points": query(f"{sql} ORDER BY name", params)}


if __name__ == "__main__":
    if not DB_PATH.is_file():
        raise SystemExit(f"Database not found: {DB_PATH} (set GARMIN_DB)")
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8891")))
