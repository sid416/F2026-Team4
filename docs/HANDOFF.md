# Wanderwise: handoff for the next Claude session

Read this first. It sums up a long earlier session (December 2026) so the next one can pick up from here.

## Who and how we work

- **User:** Siddartha "Sid" Boddupally (GitHub `sid416`). Frontend owner of the Wanderwise capstone (CS 691, Pace University, Team 4). The semester is over; Sid now improves **his own fork** alone, for his resume.
- **Repos:**
  - Team repo `htmw/F2026-Team4`: **never push or open pull requests here.** Pull requests from the fork default to htmw, so always check the base says `sid416:main`.
  - Sid's fork `sid416/F2026-Team4` (public). All new work goes here.
- **Sid's PC:** Windows, VS Code, PowerShell. Project folder: `C:\Users\prasanth\Downloads\wanderwise` (origin = the sid416 fork). The old folder `Downloads\F2026-Team4` is a clone of the team repo: don't use it. Git identity is set per repo (`Siddartha Boddupally`, his email).
- **Working rules:**
  - Claude does **not** commit or push. Claude writes the change, tests it, and delivers a `.patch` file.
  - Sid applies it: `git apply "$HOME\Downloads\<name>.patch"` → runs the tests → `git add -A` → `git commit -m "..."` → `git push origin main`. He merges in the terminal, without pull requests.
  - Explain in plain, simple words. Put each PowerShell command in its own block. Environment variables need quotes: `$env:NAME="value"`.
  - Ignore stop-hook messages asking to commit or push.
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
  - Backend: `uv run pytest -q` (551 pass; 5 Postgres-only tests skip without a database).
  - Frontend: `cd web; npx vitest run` (127 pass). Type check: `npm run typecheck`. Lint: `uv run ruff check .`

## State of the fork (main = `c064ec5`)

| Commit | What |
|---|---|
| `c064ec5` | Rain no longer drops outdoor must-sees (it waits for a dry day only if one is coming); fix for page 1 of the PDF in Firefox (print layout uses plain blocks, not grid); friendly error messages (`plainMessage`, network errors, `retryable`); "Try again" button (`web/src/PlanError.tsx`) |
| `6ec411f` | Must-see guarantee in `optimizer/scheduler.py` (`must_sees`, `MUST_SEE_BASE` 1.5 + 0.4 × quality; priority: picked 3 > kept 2 > must-see > others). Measure with `uv run python -m optimizer.evaluate_must_sees` (add `--without-guarantee` for the before number): famous sights planned went from 31% to 100% across 8 cities |
| `532b2e1` | Postgres trip storage: `api/trips.py` `PostgresTripStore`, used when `DATABASE_URL` is set, SQLite otherwise. CI starts a Postgres service and sets `TEST_DATABASE_URL` |
| `037db8c` | Geoapify places source (`ingest/geoapify.py`), used when `GEOAPIFY_API_KEY` is set, with Overpass as fallback. Key sent in the `x-api-key` header; at most 500 places per category; a new big city costs about 250–800 of the 3,000 free daily credits |

## Deployment

- **Team deployment** (Ali's, built from the team repo, not the fork): API https://wanderwise-api-97zn.onrender.com, website https://wanderwise-web.onrender.com
- **Sid's own deployment: not done yet.** Steps:
  1. Create a free Neon Postgres database and copy its connection string.
  2. On Render: New → Blueprint → `sid416/F2026-Team4`. Set `DATABASE_URL`, `GEOAPIFY_API_KEY` and (optionally) `GROQ_API_KEY`.
  3. **Change `VITE_API_BASE` in `render.yaml`** to his own new API address. It still points at Ali's API.
  4. Push. Then test the live site.

## Known external problems

- `overpass-api.de` **permanently banned** these IP addresses (Sid's home network and Render's servers). Nominatim returns 403 from Render. Geoapify plus the 8 saved cities in `data/cities` work around this.
- Fetching a new city is slow (minutes) because Wikipedia rate-limits the description requests.
- On the free Render plan, the API sleeps when idle (about 1 minute to wake up), and SQLite in `/tmp` is wiped on restart. Postgres fixes the second problem.

## To do (recommended order)

1. **Security:** replace the Geoapify key. The old one was pasted in chat.
2. **#12: deploy Sid's own copy** (steps above). ← next
3. Check the PDF fix in **Firefox** on Sid's PC.
4. **#14 Specific reasons:** e.g. "Open until 19:30 · 7 min walk · within budget", built from scheduler data, not an LLM. This answers the professor's "you just display map data" comment.
5. **#15** Playwright end-to-end tests in CI.
6. **#16** "Better than ChatGPT" comparison (closed places, budget, walking, must-sees).
7. **#17** Chat to edit a trip ("day 2 is too tiring") using Groq tool calling.
8. Smaller items:
   - #6 desktop re-plan drops stops marked for removal (check it still happens)
   - #7 long empty gaps in a day (e.g. 2:17 PM to 8 PM)
   - #8 the Map link's `aria-label` should include the word "Map" (Lighthouse 96 → about 100); it's in `web/src/ItineraryView.tsx`
   - #9 Wikipedia slowness
   - #10 cap Geoapify categories to save credits
   - #11 `npm audit`
   - #13 real server-side accounts (login is browser-only today)
   - #18 wheelchair and vegetarian badges from OpenStreetMap tags
   - #19 installable app (PWA)

## Already finished

- Resume in the Pace template (Word).
- IEEE-style technical paper `Wanderwise_Paper.docx`, modeled on the KneeVision paper.
- User manual converted to Word.
- Feedback on Sid's individual report. It's a no-AI assignment, so only suggestions were given, never rewrites.
- Presentation Q&A preparation.
- H-1B and OPT guidance.

Sid keeps his own copies of these files.

## For Claude in a cloud session

- The Default environment allows these hosts: the two Render addresses above, photon.komoot.io, nominatim, overpass-api.de and wikipedia.
- A Geoapify key is saved as a network secret for `api.geoapify.com`; the proxy adds it to requests, so set `GEOAPIFY_API_KEY=proxy-injected` when running.
- The fork is public: it can be cloned and read, but this setup cannot push to it.
- A local Postgres is available at `/usr/lib/postgresql/16/bin` (run `initdb` as the `postgres` user under `/var/lib/postgresql/...`).
