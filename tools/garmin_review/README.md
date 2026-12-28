# Garmin data review viewer

Temporary local tool for looking at the new Garmin scrape on a map, by US state or country.
Courses that share one coordinate show as a numbered orange badge.

```bash
uv run --project backend python tools/garmin_review/app.py   # http://127.0.0.1:8891
```

Reads `../garmin-golf/data/golf.db` read-only (override with `GARMIN_DB`; port with `PORT`).

This repo is public: no course data, user data or review outputs go in this folder.
Outputs belong in `plans/garmin_review/`, which is gitignored.
