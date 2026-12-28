# Garmin migration

Builds a **copy** of the app database with Garmin as the course list. The source is opened
read-only. Nothing here touches production.

    uv run --project backend python tools/garmin_migrate/migrate.py

Output goes to `plans/garmin_migration/` (gitignored, because it holds user and Garmin data):

* `golf_mapper.db`: the migrated copy
* `unlinked_neighbours.csv`: kept courses that are not linked but have a new Garmin row within 1 km
* `added_by_country.csv`: new courses per country, and how many have no state code

Courses that someone has played or that are on a ranking list keep their ids. All other old courses are
removed. The script stops if a kept course still needs a decision in the review viewer
(`tools/garmin_review`).

## The next import (not built)

* `courses.garmin_id` is the scraper's course id.
* A `course_overrides` row means the value was edited: do not overwrite it. `field` of
  `deleted:<garmin_id>` means do not add that course back.
* Courses with `id <= garmin_imports.last_id_before` came from the old data: never overwrite their
  names or address.
* Drop the `trg_course_override_*` triggers while importing and recreate them afterwards.
