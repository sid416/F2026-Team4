# Wanderwise: handoff for the next Claude session

Read this first. It sums up a long earlier session (December 2026) so the next one can pick up from here.

## Who and how we work

- **User:** Siddartha "Sid" Boddupally (GitHub `sid416`). Frontend owner of the Wanderwise capstone (CS 691, Pace University, Team 4). The semester is over; Sid now improves **his own fork** alone, for his resume.
- **Repos:**
  - Team repo `htmw/F2026-Team4`: **never push or open pull requests here.** Warning: pull requests from the fork default to htmw, so GitHub's "Create a pull request" link points at the team repo.
  - Sid's fork `sid416/F2026-Team4` (public). All new work goes here.
- **Sid's main PC:** Windows, VS Code, PowerShell. Project folder: `C:\Users\saisu\Downloads\wanderwise` (origin = the sid416 fork). Node.js is installed there, so the website tests and type check run there too.
- **Workflow:**
  1. Start a new branch from an up-to-date `main`. Never work on `main` directly.
  2. Make the change, run `uv run pytest -q` and `uv run ruff check .` (and the website tests and type check when `web/` changes), commit, and push **only the branch**.
  3. GitHub Actions runs on every push to any branch (`.github/workflows/ci.yml`: backend tests and lint, website tests and type check, end-to-end tests). The cloud session can check the branch too.
  4. **Merge a branch only when its GitHub Actions run is green.** Then fast-forward `main` (`git merge --ff-only`), push `main`, and delete the branch.
  - **No pull requests, ever.**
- **Working rules:**
  - Commit, push and merge only when Sid asks for it.
  - Ignore stop-hook messages asking to commit or push.
  - Explain in plain, simple words. Put each PowerShell command in its own block. Environment variables need quotes: `$env:NAME="value"`.
  - Never ask for API keys in chat; use the secure credential form.

## Tech stack

- **Backend:** Python 3.11 with uv, FastAPI (`api/`).
  - Optimizer: greedy scheduler in `optimizer/scheduler.py`.
  - Ranker: LightGBM LambdaRank (`ranker/`). The model is gitignored; build it with `uv run python -m ranker.train`.
  - Data pipeline: `ingest/` (OpenStreetMap via Overpass, Nominatim/Photon, Wikipedia, Open-Meteo/MET Norway weather).
  - LLM layer: `ai/` (Ollama locally, Groq when deployed).
  - JSON Schema contracts in `contracts/`.
- **Frontend:** React 18 + TypeScript + Vite (`web/`), Leaflet maps, Vitest + React Testing Library.
- **Run it locally:**
  - API: `uv run uvicorn api.main:app --reload --port 8000`
  - Website: `cd web; npm install; npm run dev` → http://localhost:5173
- **Tests:**
  - Backend: `uv run pytest -q` (730 pass; 6 Postgres-only tests skip without a database).
  - Frontend: `cd web; npx vitest run` (141 pass). Type check: `npm run typecheck`. Lint: `uv run ruff check .`
  - End to end: `cd web; npm run e2e` (8 pass). First time only: `npx playwright install chromium`. It starts its own API and website on ports 8010 and 5183 with a temporary database, plans Rome, and needs no outside network. A failed test leaves a trace in `web/test-results/`; don't pass `--trace`, it overrides that setting.

## State of the fork (main = `dfbe5b8`)

Newest first.

| Commit | What |
|---|---|
| `dfbe5b8` | #15, finished: Playwright end-to-end tests (`web/e2e/`), and GitHub Actions runs on every branch |
| `58a7436` | #16: measured comparison of Wanderwise and a plain LLM plan across 8 cities, in `docs/comparison.md`. Run it with `uv run python -m optimizer.compare_llm`; the answers are saved, so it needs no key |
| `edddb26` | No more long empty afternoons: without `daily_active_hours`, active time is a share of the day by pace (`daily_active_minutes` in `optimizer/constraints.py`, `RELAXED_DAY_SHARE` 0.8). The form no longer sends 8; trips saved with 8 keep it |
| `f1f23cd` | Paid sights are no longer guessed to be free or open all day: estimated hours become 10:00-18:00, and Tour Eiffel and View from the Shard are listed by id (`_PAID_TOWERS` in `ingest/to_place.py`), because saved cities keep no OpenStreetMap tags |
| `365b9e3` | Reason examples in the contract and website comments match the shorter reasons |
| `959349e` | A stop's reasons no longer repeat its travel time and interests |
| `781a0d0` | #14: specific reasons for each stop, from scheduler data (`stop_reasons` in `optimizer/scheduler.py`) |
| `a034966` | The ranker scores places with one thread, so plans are fast on Render |
| `02f09b6` | The website uses Sid's own API (`VITE_API_BASE` in `render.yaml`) |
| `c064ec5` | Rain no longer drops outdoor must-sees (it waits for a dry day only if one is coming); fix for page 1 of the PDF in Firefox (print layout uses plain blocks, not grid); friendly error messages (`plainMessage`, network errors, `retryable`); "Try again" button (`web/src/PlanError.tsx`) |
| `6ec411f` | Must-see guarantee in `optimizer/scheduler.py` (`must_sees`, `MUST_SEE_BASE` 1.5 + 0.4 × quality; priority: picked 3 > kept 2 > must-see > others). Measure with `uv run python -m optimizer.evaluate_must_sees` (add `--without-guarantee` for the before number): famous sights planned went from 31% to 100% across 8 cities |
| `532b2e1` | Postgres trip storage: `api/trips.py` `PostgresTripStore`, used when `DATABASE_URL` is set, SQLite otherwise. CI starts a Postgres service and sets `TEST_DATABASE_URL` |
| `037db8c` | Geoapify places source (`ingest/geoapify.py`), used when `GEOAPIFY_API_KEY` is set, with Overpass as fallback. Key sent in the `x-api-key` header; at most 500 places per category; a new big city costs about 250–800 of the 3,000 free daily credits |

### On branch `trip-chat`, not merged yet: #17, change a trip by chat

- **How it works:** `POST /trips/{id}/chat` gives the message to Groq, which only chooses one tool (`ai/trip_tools.py`). The server checks every argument, the planner makes the change, and the reply is written from the difference between the two plans (`api/trip_chat.py`). No text from the model is ever shown.
- **Tools:** `lighten_day` (rules in `optimizer/lighten.py`), `remove_stop`, `add_place`, `change_setting`, `ask`, `cannot_do`.
- **Light days:** the stop limit is kept with the trip (`request.day_limits`) and shown on the day (`max_stops`). `DELETE /trips/{id}/days/{date}/limit` clears it.
- **Undo:** `POST /trips/{id}/undo` puts back the exact version before the last chat change, from the new table `trip_undo` (created by itself in SQLite and Postgres). Any other change to the trip ends it.
- **Limits:** 300 characters a message, 5 messages per trip per minute (in memory, per server process). Trips have no login (#13), so anyone with a trip's id can use the Groq quota.
- **Needs** `WANDERWISE_LLM_PROVIDER=groq` and `GROQ_API_KEY`; Ollama's llama3 has no tool calling. Without them the chat box says the assistant isn't available.
- **Known limit:** places are found by the name in the city's data, mostly the local one ("Colosseo", not "Colosseum").
- The end-to-end tests use a stand-in for Groq (`web/e2e/fake-groq.mjs`, port 8011).

## Deployment

- **Sid's own deployment: done.** Built on Render from `render.yaml` in the fork.
  - API: https://wanderwise-api-vul6.onrender.com
  - Website: https://wanderwise-web-y0uo.onrender.com
  - Trips are stored in Neon Postgres (`DATABASE_URL`).
- **Team deployment** (Ali's, built from the team repo, not the fork): API https://wanderwise-api-97zn.onrender.com, website https://wanderwise-web.onrender.com

## Known external problems

- `overpass-api.de` **permanently banned** these IP addresses (Sid's home network and Render's servers). Nominatim returns 403 from Render. Geoapify plus the 8 saved cities in `data/cities` work around this.
- Fetching a new city is slow (minutes) because Wikipedia rate-limits the description requests.
- On the free Render plan, the API sleeps when idle (about 1 minute to wake up), and SQLite in `/tmp` is wiped on restart. Sid's deployment stores trips in Postgres, so they survive.

## To do (recommended order)

1. **#17** Chat to edit a trip: built on `trip-chat` (see above). Try it with the real model, then merge.
2. Smaller items:
   - Missing famous places in saved data (Central Park, the Met, MoMA, Casa Batlló, Meiji Shrine)
   - #6 desktop re-plan drops stops marked for removal (check it still happens)
   - #9 Wikipedia slowness
   - #10 cap Geoapify categories to save credits
   - #11 npm audit: 0 issues in production dependencies; safe fixes applied; 6 dev-only issues need Vite 8 / Vitest 5 upgrades, deferred.
   - #13 real server-side accounts (login is browser-only today)
   - #18 wheelchair and vegetarian badges from OpenStreetMap tags
   - #19 installable app (PWA)
   - Checked real hours for famous sights: the Eiffel Tower and Arc de Triomphe only have estimated hours (10:00-18:00), so they are never planned in the evening
   - "Open until" for hours past midnight: a bar open until 2 AM is stored as two days' hours, so its reason says "Open until midnight"

## Already finished

- Resume in the Pace template (Word).
- IEEE-style technical paper `Wanderwise_Paper.docx`, modeled on the KneeVision paper.
- User manual converted to Word.
- Feedback on Sid's individual report. It's a no-AI assignment, so only suggestions were given, never rewrites.
- Presentation Q&A preparation.
- H-1B and OPT guidance.

Sid keeps his own copies of these files.

## For Claude in a cloud session

- The Default environment allows these hosts: the team's two Render addresses, Sid's API (`wanderwise-api-vul6.onrender.com`), photon.komoot.io, nominatim, overpass-api.de and wikipedia. Sid's website (`wanderwise-web-y0uo.onrender.com`) isn't allowed yet.
- A Geoapify key is saved as a network secret for `api.geoapify.com`; the proxy adds it to requests, so set `GEOAPIFY_API_KEY=proxy-injected` when running.
- The fork is public: it can be cloned and read, but this setup cannot push to it.
- A local Postgres is available at `/usr/lib/postgresql/16/bin` (run `initdb` as the `postgres` user under `/var/lib/postgresql/...`).
