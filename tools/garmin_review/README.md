# Garmin data review viewer

Temporary local tool for looking at the new Garmin scrape on a map, by US state or country.
Courses that share one coordinate show as a numbered orange badge.

```bash
uv run --project backend python tools/garmin_review/viewer.py   # http://127.0.0.1:8891
```

Reads `../garmin-golf/data/golf.db` read-only (override with `GARMIN_DB`; port with `PORT`).

This repo is public: no course data, user data or review outputs go in this folder.
Outputs belong in `plans/garmin_review/`, which is gitignored.

## Crosswalk

Matches every played, ranked and manual current course to a row in the new data.

```bash
uv run --project backend python tools/garmin_review/crosswalk.py
```

Writes `plans/garmin_review/crosswalk.csv`. Statuses: `matched`, `review`, `missing`, `decided`, `carry_over`.
Do not edit that file, because each run replaces it. Put hand decisions in
`../keys/golfMapperDB/garmin_review_decisions.csv` with the columns `current_id,new_id,point,lat,lon,note`
(an empty `new_id` carries the current course over). Override the path with `GARMIN_DECISIONS`.

## Review mode

Choose "Review crosswalk" in the viewer. For each course, pick the Garmin row and keep your point or take
Garmin's, or mark it as not in Garmin. Decisions are saved to the decisions file as you go and can be undone.
One Garmin row can be given to only one current course.
