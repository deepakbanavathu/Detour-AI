# Coding standards

These are the conventions this repository already follows, written down so they stay that way. Where a rule has a
check, the check is named. Change a rule here first, then the code.

## Stack

- Python 3.12, FastAPI, psycopg 3 with a connection pool.
- PostgreSQL with PostGIS, pgRouting, h3, TimescaleDB and pgcrypto.
- Static HTML pages with their script inline, MapLibre from a CDN pinned by integrity hash.
- Docker Compose for the stack; osm2pgsql for the import.

## Names

| Where | Rule | Example |
| --- | --- | --- |
| Python files, functions, variables | snake_case (PEP 8) | `trip_reroute`, `test_reach_db.py` |
| Python classes | PascalCase | `RouteResult` |
| Python constants | UPPER_SNAKE_CASE | `PUBLIC_REQS_PER_MIN` |
| A name private to its module | leading underscore | `_snap` |
| JavaScript in the pages | camelCase | `showOnWaze` |
| JSON the API returns or accepts | snake_case. This is the API contract: a key is never renamed | `snap_from`, `valid_to` |
| SQL tables, columns, functions | snake_case, always written with their schema | `net.edge_dim`, `net.recompute_reach()` |
| Migrations | three-digit number, then what it does | `022_reach_mask.sql` |
| Environment variables | UPPER_SNAKE_CASE, documented in `.env.example` | `PUBLIC_BASE_URL` |
| The product, where a person reads it | Akrid DetourAI | page titles, brand headings, the API title |
| The product, as an identifier | `akrid_detourai` | the database, the Compose project, containers, network, volumes |
| The database login | `detour` (unchanged; passwords and grants hang off it) | `postgresql://detour:...@db:5432/akrid_detourai` |

## Layout

```
api/app/main.py        the application: start-up, middleware, router registration. No endpoints.
api/app/deps.py        what several routers share: admin check, caller identity, public rate limits, small parsers
api/app/routers/       one module per API area; each defines `router` and its endpoints
api/app/<domain>.py    the logic: routing, packs, zones, gazetteer, brief, feedback, usage ...
api/app/channels/      WhatsApp, Telegram, SMS: conversation, storage, fan-out
api/app/ingest/        feed and API pollers
api/app/static/        the pages
db/migrations/         schema and data changes, applied once each, in order
import/                OSM import scripts
tests/                 unit tests (no network, no database)
tests/integration/     database tests (`-m db`) and live tests (`-m live`)
tests/ui/              browser tests on preview data
tests/data/            data the tests read; nothing private (a person's own pins and trips go in verify/inputs, which git ignores)
docs/                  guides and the test scenario list
```

- An endpoint lives in the router for its area and stays thin: read the request, call the domain module, shape the answer.
- A router never imports another router or `main`. What two routers need goes in `deps.py`.
- State held in memory (rate-limit windows, caches) is defined once, in one module.

## Python

- Lint: `ruff check api/app tests scripts verify`, rules in `pyproject.toml`. CI runs the same command.
- No secret, token or connection string in source, tests, logs or docs.
- A value that is an estimate says so in a comment where it is defined (`config.py`).
- Comments say why, not what. A fix that a later change could undo carries a one-line `GUARD <key>: <reason>` comment.

## SQL

- Every statement names the schema.
- Parameters are passed to the driver, never formatted into the string. The one exception is the edge-cost SQL in `routing.py`, which interpolates numbers from the profile table only.
- A rule that the import and a migration both need lives in a function created by a migration, and both call it.
- `LEAST` and `GREATEST` ignore NULL. Never cap a nullable value with them; use `CASE`.
- Text stored for searching goes through `geo.norm_alias` (it keeps Telugu, Hindi, Urdu and neighbouring scripts); typed text goes through `gazetteer.search_text`, its Python twin. `geo.norm_name` is Latin-only and decides road links: do not use one where the other is meant.
- A nearest-neighbour `ORDER BY geom <-> point` takes the point from the parameters, not from a joined row, or the spatial index is not used.
- Migrations are additive and can be run on a database that already holds data. A destructive statement needs its own sign-off.
- Check: `python scripts/check_sql.py` parses every SQL file and every statement embedded in the modules it lists. A new module with SQL is added to that list.

## Tests

- A test name is a sentence saying what must hold: `test_a_forged_forwarded_host_does_not_unlock_private_paths`.
- A new test is run against the unfixed code first and seen to fail.
- A test exercises the real code path. It does not re-implement the logic it checks, and it does not stub the thing the behaviour depends on.
- A database test removes what it creates, or runs inside a transaction it rolls back.
- A change to who may use a road, or to a route, is compared before and after on a fixed set of trips.

## Before a change is done

- `python -m pytest tests --ignore=tests/ui --ignore=tests/integration`
- `python scripts/check_sql.py`
- `ruff check api/app tests scripts verify`
- `python -m pytest tests/ui` when a page changed (`DETOUR_UI_WAIT_MS=4000` makes a failing page test fail in seconds while it is being written)
- `DETOUR_DB=... python -m pytest -m db tests/integration` when SQL, routing or a migration changed
- `docs/TEST_SCENARIOS.md` and the counts in `README.md` updated

## Commits

`type(scope): what changed`, where type is one of `feat`, `fix`, `perf`, `refactor`, `test`, `docs`. The body says why,
what was checked, and what was not run.
