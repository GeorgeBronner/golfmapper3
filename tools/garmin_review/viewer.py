"""Throwaway viewer for the new Garmin scrape, with a review mode for the crosswalk.

Run from the repo root:  uv run --project backend python tools/garmin_review/viewer.py

Databases are opened read-only. The only file written is the decisions CSV (see crosswalk.py).
Serves course data only, never anything about users beyond whether a course was played.
"""

import csv
import os
import threading
from functools import cache
from pathlib import Path
from typing import Literal

import crosswalk
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

HERE = Path(__file__).resolve().parent
FIELDS = ["id", "lat", "lon", "name", "holes", "address", "city", "is_new"]
NEARBY = 12
# Optional research notes (current_id,question,evidence) for courses still needing a person.
RESEARCH = crosswalk.OUTPUT.with_name("research.csv")

app = FastAPI()
# Stops another website from reaching this server through a DNS name that resolves to 127.0.0.1.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
decisions_lock = threading.Lock()


def query(sql: str, params: tuple = ()) -> list:
    return crosswalk.query(crosswalk.NEW_DB, sql, params)


@cache
def automatic() -> tuple[dict[int, dict], dict]:
    """The crosswalk without any hand decisions; those are laid over it on each request."""
    rows, loaded = crosswalk.build({})
    return {r["current_id"]: r for r in rows}, loaded


def with_decision(row: dict, decision: dict | None) -> dict:
    if decision is None:
        return row
    _, loaded = automatic()
    n = loaded["new"].get(int(decision["new_id"])) if decision["new_id"] else None
    point = (row["current_lat"], row["current_lon"])
    return row | {
        "status": "decided" if decision["new_id"] else "carry_over",
        "reason": "",
        "note": decision["note"],
        "keep_point": decision.get("point") or row["keep_point"],
        "other_lat": float(decision["lat"]) if decision.get("lat") else "",
        "other_lon": float(decision["lon"]) if decision.get("lon") else "",
        "new_id": n["id"] if n else "",
        "new_name": n["name"] if n else "",
        "new_lat": n["lat"] if n else "",
        "new_lon": n["lon"] if n else "",
        "km_apart": round(crosswalk.km(point, (n["lat"], n["lon"])), 2) if n and point[0] is not None else "",
    }


def review_row(current_id: int) -> dict:
    rows, _ = automatic()
    if current_id not in rows:
        raise HTTPException(status_code=404, detail="Not a course under review")
    return rows[current_id]


@app.get("/")
def page():
    return FileResponse(HERE / "index.html")


@app.get("/review.js")
def review_script():
    return FileResponse(HERE / "review.js", media_type="text/javascript")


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
    return {"fields": FIELDS, "points": [tuple(r) for r in query(f"{sql} ORDER BY name", params)]}


@app.get("/api/review")
def review_list():
    rows, _ = automatic()
    decisions = crosswalk.read_decisions()
    ordered = sorted(rows.values(), key=lambda r: (-r["played"], -r["ranked"], r["current_club"]))
    notes = read_research()
    return [with_decision(r, decisions.get(r["current_id"])) | notes.get(r["current_id"], {}) for r in ordered]


def read_research() -> dict[int, dict]:
    if not RESEARCH.is_file():
        return {}
    with RESEARCH.open(newline="", encoding="utf-8-sig") as f:
        return {int(r["current_id"]): {"question": r["question"], "evidence": r["evidence"]} for r in csv.DictReader(f)}


@app.get("/api/review/{current_id}")
def candidates(current_id: int, q: str = ""):
    """New rows this course could be: the nearby ones, or a name search within its country."""
    row = review_row(current_id)
    _, loaded = automatic()
    course = loaded["current"][current_id]
    point = (course["latitude"], course["longitude"])
    if q.strip():
        words = q.lower().split()
        found = {
            n["id"]: n
            for (country, _, _), cell in loaded["grid"].items()
            if country == course["country"]
            for n in cell
            if all(w in n["name"].lower() for w in words)
        }
        matches = sorted(found.values(), key=lambda n: crosswalk.km(point, (n["lat"], n["lon"])))[:30]
    else:
        scored = crosswalk.candidates(course, loaded["links"].get(current_id), loaded["grid"])
        matches = [s[5] for s in scored[:NEARBY]]
        # The suggested row can rank below the cut when another course's better match pushed it down.
        if row["new_id"] and row["new_id"] not in {n["id"] for n in matches}:
            matches.insert(0, loaded["new"][row["new_id"]])
    decisions = crosswalk.read_decisions()
    used = {int(d["new_id"]): i for i, d in decisions.items() if d["new_id"]}
    for i, r in automatic()[0].items():
        if r["status"] == "matched" and i not in decisions:
            used.setdefault(r["new_id"], i)
    return [
        {
            **{f: n[f] for f in FIELDS},
            "km": round(crosswalk.km(point, (n["lat"], n["lon"])), 2),
            "shared": loaded["shared"][(n["lat"], n["lon"])],
            "used_by": used.get(n["id"]) if used.get(n["id"]) != current_id else None,
        }
        for n in matches
    ]


class Decision(BaseModel):
    new_id: int | None  # None: not in the new data, carry the current course over
    point: Literal["current", "new", "other"] = "current"
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    note: str = Field(default="", max_length=500)


@app.put("/api/decisions/{current_id}")
def decide(current_id: int, decision: Decision):
    row = review_row(current_id)
    _, loaded = automatic()
    if decision.new_id is not None and decision.new_id not in loaded["new"]:
        raise HTTPException(status_code=422, detail="No such course in the new data")
    if decision.new_id is None and decision.point == "new":
        raise HTTPException(status_code=422, detail="There is no new point to use")
    if decision.point == "other" and (decision.lat is None or decision.lon is None):
        raise HTTPException(status_code=422, detail="A placed point needs lat and lon")
    with decisions_lock:
        decisions = crosswalk.read_decisions()
        for other, d in decisions.items():
            if other != current_id and decision.new_id is not None and d["new_id"] == str(decision.new_id):
                raise HTTPException(status_code=409, detail=f"You already gave that course to #{other}")
        decisions[current_id] = {
            "current_id": current_id,
            "new_id": "" if decision.new_id is None else str(decision.new_id),
            "point": decision.point,
            "lat": decision.lat if decision.point == "other" else "",
            "lon": decision.lon if decision.point == "other" else "",
            "note": decision.note.strip(),
        }
        crosswalk.write_decisions(decisions)
    return with_decision(row, decisions[current_id]) | read_research().get(current_id, {})


@app.delete("/api/decisions/{current_id}")
def undo(current_id: int):
    row = review_row(current_id)
    with decisions_lock:
        decisions = crosswalk.read_decisions()
        if decisions.pop(current_id, None) is not None:
            crosswalk.write_decisions(decisions)
    return row | read_research().get(current_id, {})


if __name__ == "__main__":
    if not crosswalk.NEW_DB.is_file():
        raise SystemExit(f"Database not found: {crosswalk.NEW_DB} (set GARMIN_DB)")
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8891")))
