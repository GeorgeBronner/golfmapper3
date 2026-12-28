"""Build a copy of the app database with the Garmin data added. Existing course ids are kept.

Run from the repo root:

    uv run --project backend python tools/garmin_migrate/migrate.py [--source DB] [--output DB]

The source is opened read-only; only the output copy is written. Running it again rebuilds the output.

What it does:
  * keeps the courses someone has played or that are on a ranking list, and removes all the others;
  * links the kept courses to Garmin rows (courses.garmin_id), as the crosswalk and review decisions say;
  * keeps their point unless a review decision moves it;
  * adds every other Garmin course;
  * merges duplicate courses listed in MERGES;
  * adds course_overrides and triggers, so a later import does not wipe out edits.
"""

import argparse
import csv
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "garmin_review"))

import crosswalk as cw  # noqa: E402

from app.geo import ALPHA2_TO_ALPHA3, NO_SUBDIVISIONS  # noqa: E402

OUT_DIR = REPO / "plans" / "garmin_migration"
MERGES = {30375: 26780}  # duplicate id -> id to keep (Ozarks National)
CODE_KM = 1  # an old course this close to a Garmin row lends it its state code
FIELDS = ["club_name", "course_name", "address", "city", "state", "country", "latitude", "longitude"]

# garmin_value is what Garmin had before the edit. A row means "do not overwrite on import".
SCHEMA = """
ALTER TABLE courses ADD COLUMN garmin_id INTEGER;
CREATE UNIQUE INDEX ux_courses_garmin_id ON courses(garmin_id) WHERE garmin_id IS NOT NULL;
CREATE TABLE course_overrides (
    course_id INTEGER NOT NULL, field TEXT NOT NULL, garmin_value, changed_at TEXT NOT NULL,
    PRIMARY KEY (course_id, field)
) WITHOUT ROWID;
CREATE TABLE garmin_imports (
    imported_at TEXT NOT NULL, garmin_run INTEGER, last_id_before INTEGER NOT NULL
);
"""


def triggers() -> str:
    """An import must drop these first and recreate them afterwards."""
    sql = [
        f"""
        CREATE TRIGGER trg_course_override_{field} AFTER UPDATE OF {field} ON courses
        WHEN OLD.garmin_id IS NOT NULL AND OLD.{field} IS NOT NEW.{field}
        BEGIN
            INSERT OR IGNORE INTO course_overrides VALUES (OLD.id, '{field}', OLD.{field}, datetime('now'));
        END;"""
        for field in FIELDS
    ]
    # A removed or merged course must not come back with the next import.
    sql.append("""
        CREATE TRIGGER trg_course_override_delete AFTER DELETE ON courses
        BEGIN
            DELETE FROM course_overrides WHERE course_id = OLD.id AND field NOT LIKE 'deleted:%';
            INSERT OR IGNORE INTO course_overrides
                SELECT OLD.id, 'deleted:' || OLD.garmin_id, OLD.garmin_id, datetime('now')
                WHERE OLD.garmin_id IS NOT NULL;
        END;""")
    return "".join(sql)


def alpha3(row: sqlite3.Row) -> str:
    code = row["country_code"]
    return "USA" if code in cw.TERRITORIES else ALPHA2_TO_ALPHA3.get(code.lower(), code)


class States:
    """Garmin's state names -> the app's subdivision codes, learned from old courses at the same spot."""

    def __init__(self, current: dict, new: dict):
        grid = defaultdict(list)
        for c in current.values():
            if c["state"] and c["latitude"] is not None:
                grid[(c["country"], int(c["latitude"] // 1), int(c["longitude"] // 1))].append(c)
        self.votes = defaultdict(list)
        for row in new.values():
            if not row["state"]:
                continue
            country, point = alpha3(row), (row["lat"], row["lon"])
            near = [
                (cw.km(point, (c["latitude"], c["longitude"])), c["state"])
                for dlat in (-1, 0, 1)
                for dlon in (-1, 0, 1)
                for c in grid.get((country, int(row["lat"] // 1) + dlat, int(row["lon"] // 1) + dlon), [])
            ]
            if near and min(near)[0] <= CODE_KM:
                self.votes[(country, row["state"])].append((min(near)[1], *point))

    def code(self, row: sqlite3.Row) -> str:
        country = alpha3(row)
        if row["country_code"] in cw.TERRITORIES:
            return row["country_code"]
        votes = self.votes.get((country, row["state"]))
        if country in NO_SUBDIVISIONS or not votes:
            return ""
        code, count = Counter(v[0] for v in votes).most_common(1)[0]
        if count / len(votes) >= 0.8:
            return code
        # One Garmin region covering several codes (London boroughs, say): take the closest vote.
        return min(votes, key=lambda v: cw.km((row["lat"], row["lon"]), (v[1], v[2])))[0]


def converted(row: sqlite3.Row, states: States) -> dict:
    """A Garmin row in the app's columns."""
    club, _, course = (part.strip() for part in row["name"].partition("~"))
    course = " - ".join(part.strip() for part in course.split("~")) if course else club
    country, state = alpha3(row), states.code(row)
    address = ", ".join(p for p in (row["address"], row["city"], state, country) if p)
    return {
        "club_name": club,
        "course_name": course,
        "address": address,
        "city": row["city"] or "",
        "state": state,
        "country": country,
        "latitude": row["lat"],
        "longitude": row["lon"],
    }


def link_courses(kept: set[int], new: dict, rows: list[dict]) -> dict[int, int]:
    """current id -> Garmin id for the kept courses. The rest of them are not in Garmin."""
    links = {
        r["current_id"]: r["new_id"]
        for r in rows
        if r["current_id"] in kept and r["status"] in ("matched", "decided") and r["new_id"]
    }
    unsettled = [r["current_id"] for r in rows if r["current_id"] in kept and r["status"] in ("review", "missing")]
    if unsettled:
        sys.exit(f"decide these courses in the review viewer first: {unsettled}")
    assert len(set(links.values())) == len(links), "a Garmin row was linked twice"
    assert all(n in new for n in links.values())
    return links


def merge(db: sqlite3.Connection, old: int, keep: int) -> None:
    for table, column in (
        ("user_courses", "course_id"),
        ("ranking_entries", "course_id"),
        ("course_requests", "course_id"),
        ("course_requests", "approved_course_id"),
    ):
        # A unique constraint makes this fail loudly if both ids appear in one edition or for one user.
        db.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (keep, old))
    db.execute("DELETE FROM courses WHERE id = ?", (old,))


def migrate(source: Path, output: Path) -> None:
    if source.resolve() == output.resolve():
        sys.exit("the output must not be the source")
    cw.CURRENT_DB = source
    current = {r["id"]: r for r in cw.query(source, "SELECT * FROM courses")}
    if "garmin_id" in next(iter(current.values())).keys():
        sys.exit("the source is already migrated")
    decisions = cw.read_decisions()
    rows, loaded = cw.build(decisions)
    new = loaded["new"]
    referenced = {
        r[0] for r in cw.query(source, "SELECT course_id FROM user_courses UNION SELECT course_id FROM ranking_entries")
    }
    kept = referenced - set(MERGES)
    links = link_courses(kept, new, rows)
    states = States(current, new)
    dropped = sorted(set(current) - referenced - set(MERGES))

    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(output)) as dst:
            src.backup(dst)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with closing(sqlite3.connect(output)) as db, db:
        db.executescript("BEGIN;" + SCHEMA)
        last_id = max(current)
        overrides = []

        for course_id, new_id in links.items():
            course, garmin = current[course_id], converted(new[new_id], states)
            point = (course["latitude"], course["longitude"])
            decision = decisions.get(course_id, {})
            if decision.get("point") == "new":
                point = (garmin["latitude"], garmin["longitude"])
            elif decision.get("point") == "other":
                point = (float(decision["lat"]), float(decision["lon"]))
            if point != (garmin["latitude"], garmin["longitude"]):
                overrides += [
                    (course_id, "latitude", garmin["latitude"], now),
                    (course_id, "longitude", garmin["longitude"], now),
                ]
            db.execute(
                "UPDATE courses SET garmin_id = ?, latitude = ?, longitude = ? WHERE id = ?",
                (new_id, *point, course_id),
            )

        # Reviewed points for courses that are not in Garmin.
        for course_id, decision in decisions.items():
            if course_id in kept and course_id not in links and decision["point"] == "other":
                db.execute(
                    "UPDATE courses SET latitude = ?, longitude = ? WHERE id = ?",
                    (float(decision["lat"]), float(decision["lon"]), course_id),
                )

        for old, keep in MERGES.items():
            if old in current:
                merge(db, old, keep)

        # Before the triggers exist: these were never in Garmin, so there is nothing to remember.
        db.executemany("DELETE FROM courses WHERE id = ?", ((i,) for i in dropped))

        linked = set(links.values())
        added = sorted(i for i in new if i not in linked)
        columns = ["id", *FIELDS, "created_at", "garmin_id"]
        db.executemany(
            f"INSERT INTO courses ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            (
                (course_id, *(converted(new[i], states)[f] for f in FIELDS), now, i)
                for course_id, i in enumerate(added, start=last_id + 1)
            ),
        )
        db.executemany("INSERT INTO course_overrides VALUES (?, ?, ?, ?)", overrides)
        run = max(r["last_seen_run"] for r in new.values())
        db.execute("INSERT INTO garmin_imports VALUES (?, ?, ?)", (now, run, last_id))
        for statement in triggers().split("END;")[:-1]:
            db.execute(statement + "END;")

    with closing(sqlite3.connect(output)) as db:
        db.execute("VACUUM")
        broken = db.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            sys.exit(f"the output has broken references: {broken[:5]}")

    write_reports(output.parent, current, kept, links, new, added, states)
    print(f"old courses: {len(current)}, kept: {len(kept)}, removed: {len(dropped)}, merged: {len(MERGES)}")
    print(f"kept and linked to Garmin: {len(links)}, kept but not in Garmin: {len(kept) - len(links)}")
    print(f"Garmin rows: {len(new)}, added: {len(added)}")
    print(f"override rows: {len(overrides)}")
    print(f"wrote {output}")


def write_reports(folder: Path, current: dict, kept: set, links: dict, new: dict, added: list, states: States) -> None:
    # A kept course with no Garmin link but a Garmin row next to it may now appear twice.
    with (folder / "unlinked_neighbours.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["course_id", "club", "course", "garmin_id", "garmin_name", "km"])
        for course_id in sorted(kept - set(links)):
            c = current[course_id]
            for i in added:
                n = new[i]
                if abs(n["lat"] - c["latitude"]) > 0.02:
                    continue
                distance = cw.km((n["lat"], n["lon"]), (c["latitude"], c["longitude"]))
                if distance <= 1:
                    writer.writerow([course_id, c["club_name"], c["course_name"], i, n["name"], round(distance, 2)])
    total = Counter(alpha3(new[i]) for i in added)
    blank = Counter(alpha3(new[i]) for i in added if not states.code(new[i]))
    with (folder / "added_by_country.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["country", "added", "without_state"])
        writer.writerows((c, n, blank[c]) for c, n in total.most_common())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--source", type=Path, default=cw.CURRENT_DB)
    parser.add_argument("--output", type=Path, default=OUT_DIR / "golf_mapper.db")
    args = parser.parse_args()
    migrate(args.source, args.output)


if __name__ == "__main__":
    main()
