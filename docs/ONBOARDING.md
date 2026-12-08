# Start here

For anyone new to this repository: what the product does, how to get it running, where each part of the code lives,
and how a change is made here. Read it once from top to bottom (about 15 minutes). After that, use it as a map.

## 1. What the product does

Akrid DetourAI reads the day's road advisories (traffic police posts, news, incident feeds), turns each one into a zone
on the road map, and routes each kind of vehicle around those zones. A scooter and a lorry get different detours,
because the roads they can use differ in width, height and rules.

| Who | What they use | Where it lives |
| --- | --- | --- |
| Operators (the team) | the console: routes, pasted advisories, the review queue, feeds | `/console`, `api/app/static/console.html` |
| Commuters | alerts on WhatsApp or Telegram, and the live route page on their phone | `api/app/channels/`, `/go/<token>`, `api/app/static/card.html` |
| Fleets and other apps | the HTTP API and the Waze-format closure feed | `/docs` on a running stack, `/v1/feeds/cifs.json` |

## 2. Your first hour: no database needed

Three of the four test suites, and every page, run without the map data or a database.

1. Clone the repository, then copy the settings file: `cp .env.example .env` (Windows: `copy .env.example .env`).
   `.env` holds passwords and keys. It is never committed.
2. Make a Python 3.12 virtual environment inside the repository and install the tools:
   ```
   python -m venv .venv
   .venv\Scripts\activate            (Windows)     source .venv/bin/activate   (macOS, Linux)
   pip install -r requirements-dev.txt
   python -m playwright install chromium
   ```
3. Run what CI runs on every push (`.github/workflows/tests.yml`):
   ```
   ruff check api/app tests scripts verify
   python scripts/check_sql.py
   python -m pytest tests --ignore=tests/ui --ignore=tests/integration
   python -m pytest tests/ui
   ```
   All green means your machine is ready.
4. Open `api/app/static/console.html` or `card.html` straight from disk in a browser. With no API to talk to, each
   page shows preview data, so you can see and change a page without the stack. The browser tests work the same way.

## 3. The whole stack (half a day the first time)

You need Docker Desktop with 16 GB of memory or more. The README's [Prerequisites](../README.md#prerequisites) and
[Quickstart](../README.md#quickstart) give the steps.

- On Windows, `import\import.bat` does all of it: creates `.env` if missing, downloads the map, starts the database,
  creates the tables and imports Hyderabad. Then `docker compose up -d` starts the API.
- Elsewhere: `make up`, `make migrate`, `make import`.
- Then open http://127.0.0.1:8080/console (sign in with `CONSOLE_PASSWORD`, or `ADMIN_TOKEN` when that is empty) and
  the API reference at http://127.0.0.1:8080/docs.
- Database tests, once the import has run:
  `DETOUR_DB=postgresql://detour:<DB_PASSWORD>@127.0.0.1:5432/akrid_detourai python -m pytest -m db tests/integration`.
  They write rows and remove them again: point them only at your own database.

## 4. What lives only on your machine

Everything in a fresh clone is committed and needed. Everything below is made on your machine, is listed in
`.gitignore`, and is never committed.

| Path | What makes it | Delete it? |
| --- | --- | --- |
| `.env` | you, from `.env.example` (`import.bat` copies it if missing) | Only if you can fill in your keys again |
| `data/*.osm.pbf` and the import's extracts | downloaded from Geofabrik by you or by `import.bat` | Yes. Download it again (it is large) |
| the database | a Docker volume made by `make up` or `import.bat` | `docker compose down -v` removes it; a full import takes 15 to 25 minutes |
| `verify/inputs/*` | `verify\verify.bat` copies `verify/templates/` there, then you add your own trips and pins | No: these are your own records |
| `verify/work/`, `verify/reports/*`, `verify/review/` | `verify\verify.bat` | Yes |
| `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `test-results/` | Python, pytest, ruff, Playwright | Yes |
| `dev/.agent/` | AI coding assistants' working notes | Yes, but the assistant loses its notes |
| `.vscode/`, `.idea/` | your editor | Your choice |
| `.update-message.txt`, `.update-delete.txt` | `apply-update.bat` | Yes |

If `git status` shows a file you did not mean to create, add it to this table and to `.gitignore` in the same change.

## 5. Map of the code

The folder layout and its rules are in [CODING_STANDARDS.md, Layout](CODING_STANDARDS.md#layout). The API modules
by area (every module's first line says what it is for):

| Area | Modules | Endpoints |
| --- | --- | --- |
| Start-up and shared | `main.py` (start-up, middleware, routers), `config.py` (every setting, from the environment), `db.py` (connection pool), `deps.py` (what routers share), `auth.py` (console sign-in), `profiles.py` (vehicle profiles) | |
| Routing | `routing.py` (pgRouting over `net.*`), `maps.py` (the Google Maps link) | `routers/routes.py`: `/v1/route`, `/v1/route/compare`, `/v1/edges/near` |
| Places | `gazetteer.py` (clean text, resolve a place name to one place, suggest while typing), `geocode.py` (fallback search) | `routers/places.py`: `/v1/places/resolve`, `/v1/places/suggest` |
| Advisories to zones | `ingest/*.py` (one poller per source), `worker.py` (polls due sources, sends alerts), `pipeline.py` (text to zone), `ir.py` (text to IR), `zones.py` (IR to zone, and its life) | `routers/zones.py`: `/v1/advisories/paste`, `/v1/zones`; `routers/admin.py`: review queue, sources |
| Commuter channel | `channels/chat.py` (the conversation), `store.py`, `fanout.py` (who is told what), `alerts.py`, `whatsapp.py`, `telegram.py`, `sms.py` | `routers/channels.py`: `/webhooks/*` |
| Trips and the live route page | `packs.py` (route packs), `usage.py` (what riders do), `feedback.py` (rider corrections), `channels/reports.py` (crowd reports and trust); pages `static/card.html`, `static/sw.js` (offline) | `routers/trips.py`: `/go/<token>`, `/v1/trips/*`; `routers/packs.py`: `/v1/packs/*`, `/v1/team-routes` |
| Feeds and the brief | `cifs.py` (Waze closure feed), `brief.py` (daily road brief); pages `static/brief.html`, `static/waze.html` | `/v1/feeds/cifs.json`, `/v1/brief` |
| Pages | `static/console.html`, `static/login.html` | `routers/pages.py` |

Outside `api/`: `db/migrations/` (the schema), `import/` (map import and the scripts that build the road network and
the place index), `scripts/` (SQL parse check, search score, smoke test), `verify/` (checks against real-world
evidence), `tests/` (section 8).

## 6. How a request moves

**An advisory becomes a detour**

```
X post, RSS item, TomTom incident  ->  ingest/<source>.py, called by worker.py for every due source
text pasted in the console         ->  POST /v1/advisories/paste
            both  ->  pipeline.process_sentence
                        gazetteer.normalize    clean the text, expand short forms
                        ir.extract             what happened, why, where (regex; an LLM only when LLM_BASE_URL is set)
                        gazetteer.resolve      each place name to one place; a name it cannot place goes to the review queue
                        zones.resolve_zone     the polygon: anchors, a buffer by cause, the direction
                        zones.commit_zone      store it; geo.apply_zone() marks the affected roads in net.edge_dynamic
routing.py reads net.edge_dynamic on the next route request; worker.py runs channels/fanout.py to tell subscribers.
```

**A route request**: `GET /v1/route` in `routers/routes.py`, then `routing.route()`, which runs pgRouting over `net.*`
with `net.edge_dynamic` on top, then `maps.py` builds the Google Maps link.

**A rider on the live route page**: the link `/go/<token>` (`routers/trips.py`) serves `card.html`; the page loads the
trip's pack from `/v1/trips/<token>` (`packs.py`) and guides in the phone's browser, offline after the first load
(`sw.js`). A report goes to `POST /v1/trips/<token>/report` (`channels/reports.create`), what the rider does to
`/v1/trips/<token>/events` (`usage.py`).

## 7. The database

| Schema | Holds |
| --- | --- |
| `osm` | the map as osm2pgsql loads it |
| `net` | the road network: edges, widths, what each vehicle may use, and `net.edge_dynamic`, the live overlay |
| `geo` | the place index (`geo.gazetteer`, `geo.gazetteer_alias`) and the zones (`geo.zone_of_avoidance`) |
| `ingest` | collected messages, their IR, the review queue, the sources |
| `client` | subscribers, trips, reports (stored encrypted where personal) |
| `flow`, `hydro`, `telemetry` | later modules: rationing, rain and drainage, fleet pings |

- A schema change is a new file in `db/migrations/` with the next number: `025_what_it_does.sql`. `make migrate`
  applies each file once and records it in `meta.migration`.
- Never edit a migration that has been applied anywhere: it will not run again there. Write a new one.
- `net.*` and the place index are rebuilt from the map by `import/*.sql`. Change those scripts, not the tables.
- `make psql` opens a SQL prompt on your database.

## 8. Making a change

1. Branch from `main`, named for the change.
2. Read [CODING_STANDARDS.md](CODING_STANDARDS.md) once: names, layout, SQL, tests, commits.
3. Find the code with the map above, then search (`git grep -n "def resolve_zone"`).
4. Write the test first, in the suite where the behaviour lives, and watch it fail before you change the code:

   | The change is in | Test in | Needs |
   | --- | --- | --- |
   | Python logic | `tests/test_<module>.py` | nothing |
   | SQL text | `python scripts/check_sql.py`, plus a database test | nothing; a database |
   | a page | `tests/ui/test_pages_preview.py` | Playwright |
   | a query, routing, a migration | `tests/integration/test_*_db.py` (`-m db`) | your database |
   | the running stack end to end | `tests/integration/test_api_live.py` (`make test-live`) | the stack |

5. Make the change. Endpoints stay thin; the logic lives in the domain module.
6. Run the checks in [Before a change is done](CODING_STANDARDS.md#before-a-change-is-done).
7. Add a row per new behaviour to [TEST_SCENARIOS.md](TEST_SCENARIOS.md) and update the test counts in the README.
8. Commit as `type(scope): what changed`. The body says why, what was checked and what was not run.

**Comments that start with GUARD.** `# GUARD <ticket>: <why>` (`--` in SQL, `//` in pages) marks a line that fixed a
real bug. Read the reason before you change that line. If it has to go, say why in the commit.

**A new setting** goes in `config.py`, in `.env.example` with a comment, and in `docker-compose.yml` when a container
needs it. Anything not yet tried for real starts switched off, and the comment in `.env.example` says why.

**Do not**: commit `.env`, keys, map files or anyone's pins and trips; edit an applied migration; import one router from
another; rename a JSON key the API returns (other apps depend on it); point tests at a shared or production database.

## 9. Where to read more

| Document | What it answers |
| --- | --- |
| [README.md](../README.md) | what works today, every feature, settings, the commands |
| [CODING_STANDARDS.md](CODING_STANDARDS.md) | how code is written and checked here |
| [TEST_SCENARIOS.md](TEST_SCENARIOS.md) | every behaviour, the test that covers it, and the manual checks |
| [SEARCH_SCORE.md](SEARCH_SCORE.md) | how well place search does, and how it is measured |
| [CHANNEL_SETUP.md](CHANNEL_SETUP.md) | connecting WhatsApp and Telegram |
| [WAZE_FEED.md](WAZE_FEED.md) | the closure feed for Waze |
| [verify/VERIFY.md](../verify/VERIFY.md) | checking the output against real trips, gates and advisories |

## 10. Words used here

| Word | Meaning |
| --- | --- |
| advisory | a notice that a road is closed, diverted, flooded or blocked |
| IR | the structured form of an advisory: event, cause, places by role, vehicles, time (`ir.py`) |
| anchor | a place named in an advisory, resolved to one row of the place index |
| gazetteer | the place index: roads, junctions, landmarks, areas and their other names |
| zone | the polygon an advisory becomes; routes avoid or pay for the roads inside it |
| profile | a vehicle class with its size and the roads it may use: `2W`, `3W`, `4W_HATCH`, `4W_SUV`, `LCV`, `HCV`, `BUS` (`net.vehicle_profile`) |
| edge | one stretch of road between two junctions in `net.*` |
| pack | a saved route made usable offline: alternates, turns, decision points |
| corridor | the roads a subscriber travels, matched against new zones to decide who is told |
| beat | a traffic police division (`beat_zone`, for example `HYD-E`) |
| review queue | advisories the pipeline could not place, waiting for a person (`/v1/review`) |
| CIFS | Waze's Closure and Incident Feed Specification (`cifs.py`) |
| H3 | a grid of hexagons used to find nearby things quickly |
| preview data | sample data a page shows when it cannot reach the API |
