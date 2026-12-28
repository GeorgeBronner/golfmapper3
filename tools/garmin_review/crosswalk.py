"""Match current courses (played, ranked or manual) to rows in the new Garmin scrape.

Run from the repo root:  uv run --project backend python tools/garmin_review/crosswalk.py

Every input database is opened read-only. Writes plans/garmin_review/crosswalk.csv (gitignored).
Hand decisions are read from the decisions file, never written by this script, so re-runs keep them.
"""

import csv
import math
import os
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from difflib import SequenceMatcher
from pathlib import Path

from app.geo import ALPHA2_TO_ALPHA3

REPO = Path(__file__).resolve().parents[2]
PROJECTS = REPO.parent
KEYS = PROJECTS / "keys" / "golfMapperDB"
CURRENT_DB = KEYS / "golf_mapper.db"
PRE_MIGRATION_DB = KEYS / "golf_mapper_before_5_16_26_migration.db"
OLD_GARMIN_DB = KEYS / "garmin.db"
NEW_DB = Path(os.environ.get("GARMIN_DB") or PROJECTS / "garmin-golf" / "data" / "golf.db")
# CSV columns: current_id,new_id,point,lat,lon,note. point is "current", "new" or "other" (then lat,lon);
# an empty new_id means "not in the new data, carry the course over".
DECISIONS = Path(os.environ.get("GARMIN_DECISIONS") or KEYS / "garmin_review_decisions.csv")
DECISION_FIELDS = ["current_id", "new_id", "point", "lat", "lon", "note"]
OUTPUT = REPO / "plans" / "garmin_review" / "crosswalk.csv"

FIRST_MANUAL_ID = 30307
SEARCH_KM = 50
TERRITORIES = {"PR", "GU", "VI", "MP", "AS"}  # stored as USA in the app

GENERIC = {"golf", "club", "course", "courses", "country", "the", "at", "of", "and", "resort", "resorts",
           "links", "cc", "gc", "g", "c", "inc", "no", "number"}  # fmt: skip
# Words that tell two courses at one club apart
DISTINCT = {"north", "south", "east", "west", "red", "blue", "white", "gold", "black", "green", "silver",
            "yellow", "orange", "old", "new", "upper", "lower", "par"}  # fmt: skip


def tokens(text: str) -> frozenset[str]:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\brtj\b", "robert trent jones", text)
    text = re.sub(r"\brobert trent jones golf trail at\b", "", text)
    # Years ("Blue Course (2010)") and "Eighteen Hole" (the main course) do not tell courses apart.
    text = re.sub(r"\b(19|20)\d\d\b|\beighteen hole\b", "", text)
    text = text.replace("'", "").replace("#", " ")
    return frozenset(t for t in re.findall(r"[a-z0-9]+", text) if t not in GENERIC)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    common = len(a & b)
    overlap = (common / len(a | b) + common / min(len(a), len(b))) / 2
    return max(overlap, SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio() * 0.9)


def split_new(name: str) -> tuple[str, str]:
    club, _, course = name.partition("~")
    return club.strip(), course.strip()


def markers(course: frozenset[str]) -> frozenset[str]:
    return frozenset(t for t in course if t in DISTINCT or t.isdigit())


def squash(text: str) -> str:
    """For spacing differences: "Southcreek" and "South Creek Course"."""
    return "".join(re.findall(r"[a-z0-9]+", re.sub(r"(?i)\bcourse\b", "", text or "").lower()))


def is_exact(course: sqlite3.Row, new_name: str) -> bool:
    return tokens(course["club_name"]) | tokens(course["course_name"]) == tokens(new_name)


def name_scores(club: str, course: str, new_name: str) -> tuple[float, float, bool]:
    """(club similarity, course similarity, course words conflict)."""
    new_club, new_course = split_new(new_name)
    a_course = tokens(course) if course != club else frozenset()
    b_course = tokens(new_course)
    whole = similarity(tokens(club) | a_course, tokens(new_club) | b_course)
    club_score = max(similarity(tokens(club), tokens(new_club)), whole)
    if a_course and b_course:
        course_score = similarity(a_course, b_course)
    elif not a_course and not b_course:
        course_score = club_score
    else:
        # One side names a course and the other does not: compare the full names.
        course_score = whole if whole >= 0.8 else 0.5
    if a_course and squash(course) == squash(new_course):
        course_score = 1.0
    a_marks, b_marks = markers(a_course), markers(b_course)
    conflict = bool(a_marks and b_marks and a_marks != b_marks)
    return club_score, course_score, conflict


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def query(path: Path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(sql, params).fetchall()


def old_garmin_links(current: dict[int, sqlite3.Row]) -> dict[int, sqlite3.Row]:
    """current id -> old Garmin row, recovered from user 1's history in both id spaces (year + name)."""
    old = {r["id"]: r for r in query(OLD_GARMIN_DB, "SELECT * FROM courses")}
    old_by_year, new_by_year = defaultdict(list), defaultdict(list)
    for r in query(OLD_GARMIN_DB, "SELECT course_id, year FROM new_user_courses WHERE user_id = 1"):
        if r["course_id"] in old:
            old_by_year[r["year"]].append(old[r["course_id"]])
    for r in query(PRE_MIGRATION_DB, "SELECT course_id, year FROM user_courses WHERE user_id = 1"):
        if r["course_id"] in current:
            new_by_year[r["year"]].append(r["course_id"])
    pairs = []
    for year, ids in new_by_year.items():
        for course_id in ids:
            c = current[course_id]
            name = tokens(c["club_name"]) | tokens(c["course_name"])
            for o in old_by_year[year]:
                score = similarity(name, tokens(o["g_course"]))
                if score >= 0.6:
                    pairs.append((score, course_id, o["id"]))
    links, used = {}, set()
    for _, course_id, old_id in sorted(pairs, reverse=True):
        if course_id not in links and old_id not in used:
            links[course_id] = old[old_id]
            used.add(old_id)
    return links


def candidates(course: sqlite3.Row, old: sqlite3.Row | None, grid: dict) -> list[tuple]:
    """Scored new rows near the current point (or the old Garmin point), best first."""
    points = [(course["latitude"], course["longitude"])] if course["latitude"] is not None else []
    if old is not None and old["g_latitude"]:
        points.append((old["g_latitude"], old["g_longitude"]))
    nearby = {}
    for lat, lon in points:
        # One degree of longitude shrinks towards the poles, so widen the search there.
        span = math.ceil(SEARCH_KM / (111 * max(math.cos(math.radians(lat)), 0.2)))
        for dlat in (-1, 0, 1):
            for dlon in range(-span, span + 1):
                for n in grid.get((course["country"], math.floor(lat) + dlat, math.floor(lon) + dlon), []):
                    nearby[n["id"]] = n
    scored = []
    for n in nearby.values():
        distance = min(km(p, (n["lat"], n["lon"])) for p in points)
        if distance > SEARCH_KM:
            continue
        club, course_score, conflict = name_scores(course["club_name"], course["course_name"], n["name"])
        if old is not None:
            old_club, _, old_course = old["g_course"].partition(" - ")
            alt = name_scores(old_club, old_course or old_club, n["name"])
            if not alt[2] and alt[0] + alt[1] > club + course_score:
                club, course_score = alt[0], alt[1]
        score = 0.45 * club + 0.35 * course_score + 0.2 * math.exp(-distance / 2)
        if conflict:
            score *= 0.5
        scored.append((score, club, course_score, conflict, distance, n))
    return sorted(scored, key=lambda s: (-s[0], s[4]))


def classify(course: sqlite3.Row, best: tuple, others: list[tuple]) -> tuple[str, str]:
    score, club, course_score, conflict, distance, n = best
    reasons = []
    if conflict:
        reasons.append("course numbers or colours differ")
    if club < 0.6 or course_score < 0.6:
        reasons.append("names differ")
    if distance > 3:
        reasons.append("far apart")
    # An exact name beats near-identical siblings ("Gamble Sands" vs "Gamble Sands ~ Scarecrow").
    exact = is_exact(course, n["name"])
    rivals = [o for o in others if not exact or is_exact(course, o[5]["name"])]
    if any(score - o[0] < 0.07 for o in rivals):
        reasons.append("another row scores about the same")
    new_course = split_new(n["name"])[1]
    if not exact and tokens(new_course):
        if course["course_name"] == course["club_name"]:
            reasons.append("new row is one particular course")
        elif "nine hole" in new_course.lower():
            reasons.append("new row is the nine-hole course")
    if any(mark in n["name"] + course["course_name"] for mark in "/+&"):
        if not exact:
            reasons.append("combination course")
    if not reasons and score >= 0.78:
        return "matched", ""
    if score >= 0.5 and club >= 0.4:
        return "review", "; ".join(reasons) or "weak score"
    return "missing", "no convincing candidate"


def load_new() -> tuple[dict[int, sqlite3.Row], dict, Counter]:
    """New courses by id, a one-degree grid of them per country, and how many share each point."""
    new = {r["id"]: r for r in query(NEW_DB, "SELECT * FROM courses WHERE status = 'active'")}
    grid = defaultdict(list)
    for n in new.values():
        code = n["country_code"]
        country = "USA" if code in TERRITORIES else ALPHA2_TO_ALPHA3.get(code.lower(), code)
        grid[(country, math.floor(n["lat"]), math.floor(n["lon"]))].append(n)
    return new, grid, Counter((n["lat"], n["lon"]) for n in new.values())


def read_decisions() -> dict[int, dict]:
    if not DECISIONS.is_file():
        return {}
    with DECISIONS.open(newline="", encoding="utf-8-sig") as f:
        return {int(r["current_id"]): r for r in csv.DictReader(f)}


def write_decisions(decisions: dict[int, dict]) -> None:
    """Replace the file in one step, so an interrupted write cannot lose earlier decisions."""
    DECISIONS.parent.mkdir(parents=True, exist_ok=True)
    partial = DECISIONS.with_suffix(".tmp")
    with partial.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=DECISION_FIELDS)
        writer.writeheader()
        writer.writerows(decisions[i] for i in sorted(decisions))
    partial.replace(DECISIONS)


def build(decisions: dict[int, dict]) -> tuple[list[dict], dict]:
    """The crosswalk rows, and what was loaded to make them."""
    current = {r["id"]: r for r in query(CURRENT_DB, "SELECT * FROM courses")}
    played = {r["course_id"] for r in query(CURRENT_DB, "SELECT course_id FROM user_courses")}
    ranked = {r["course_id"] for r in query(CURRENT_DB, "SELECT course_id FROM ranking_entries")}
    wanted = sorted(i for i in current if i in played or i in ranked or i >= FIRST_MANUAL_ID)
    new, grid, shared = load_new()

    links = old_garmin_links(current)
    found = {i: candidates(current[i], links.get(i), grid) for i in wanted}

    # Each new row goes to one current course: hand decisions first, then the best-scoring pairs.
    taken = {int(d["new_id"]): i for i, d in decisions.items() if d["new_id"]}
    assigned = {}
    pairs = [(s[0], i, s) for i, scored in found.items() if i not in decisions for s in scored if s[0] >= 0.5]
    for _, course_id, s in sorted(pairs, key=lambda p: (-p[0], p[1])):
        if course_id not in assigned and s[5]["id"] not in taken:
            assigned[course_id] = s
            taken[s[5]["id"]] = course_id

    rows = []
    for course_id in wanted:
        c, scored = current[course_id], found[course_id]
        decision = decisions.get(course_id)
        best = assigned.get(course_id) or (scored[0] if scored else None)
        if decision:
            status, reason = ("decided" if decision["new_id"] else "carry_over"), decision["note"]
            n = new.get(int(decision["new_id"])) if decision["new_id"] else None
        elif best is None:
            status, reason, n = "missing", f"nothing within {SEARCH_KM} km", None
        else:
            status, reason = classify(c, best, [s for s in scored if s[5]["id"] != best[5]["id"]])
            n = best[5]
            if course_id not in assigned:
                owner = taken.get(n["id"])
                if owner is not None:
                    status, reason = "review" if status != "missing" else status, f"best row already given to #{owner}"
        point = (c["latitude"], c["longitude"])
        default_point = "current" if course_id in played or course_id in ranked else ""
        rows.append({
            "current_id": course_id,
            "played": int(course_id in played),
            "ranked": int(course_id in ranked),
            "manual": int(course_id >= FIRST_MANUAL_ID),
            "status": status,
            "reason": reason,
            "current_club": c["club_name"],
            "current_course": c["course_name"],
            "state": c["state"],
            "country": c["country"],
            "new_id": n["id"] if n else "",
            "new_name": n["name"] if n else "",
            "score": round(best[0], 2) if best and not decision else "",
            "km_apart": round(km(point, (n["lat"], n["lon"])), 2) if n and point[0] is not None else "",
            "new_point_shared_by": shared[(n["lat"], n["lon"])] if n else "",
            "current_lat": point[0],
            "current_lon": point[1],
            "new_lat": n["lat"] if n else "",
            "new_lon": n["lon"] if n else "",
            "old_garmin_id": links[course_id]["id"] if course_id in links else "",
            "keep_point": (decision or {}).get("point") or default_point,
            "other_lat": (decision or {}).get("lat") or "",
            "other_lon": (decision or {}).get("lon") or "",
        })  # fmt: skip

    order = {"review": 0, "missing": 1, "carry_over": 2, "decided": 3, "matched": 4}
    rows.sort(key=lambda r: (-r["played"], -r["ranked"], order[r["status"]], r["current_club"]))
    return rows, {"current": current, "new": new, "grid": grid, "shared": shared, "links": links}


def main() -> None:
    decisions = read_decisions()
    rows, loaded = build(decisions)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    linked = len(loaded["links"])
    print(f"{len(rows)} courses, {linked} linked to old Garmin, {len(decisions)} hand decisions -> {OUTPUT}")
    for label, keep in (("played", lambda r: r["played"]), ("ranked only", lambda r: r["ranked"] and not r["played"]),
                        ("manual only", lambda r: not r["played"] and not r["ranked"])):  # fmt: skip
        print(f"  {label}: {dict(Counter(r['status'] for r in rows if keep(r)))}")


if __name__ == "__main__":
    main()
