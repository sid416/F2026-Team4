# Wanderwise and a plain LLM, compared

Written by `uv run python -m optimizer.compare_llm`. Do not edit by hand.

The same trip request, planned by Wanderwise and by a language model with no place data and no
tools, then scored by the same checker. Totals for 8 cities, 3 days each.

**The clearest difference is getting around.** Of the plain LLM's walks that could be checked,
29 of 48 (60%) are over the traveler's 20-minute limit, against
0 of 49 (0%) for Wanderwise. 28 of 195 (14%)
LLM stops have overlapping or impossible times, against 0 of 165 (0%).
These two rows come first because they depend on real distances and the clock, not on which
places or opening hours our data has. A long walk with too little time counts in both rows.

| Check | Wanderwise | plain LLM (gpt-oss-20b via Groq) |
|---|---|---|
| Walks over the traveler's limit | 0 of 49 (0%) | 29 of 48 (60%) |
| Overlapping or impossible times | 0 of 165 (0%) | 28 of 195 (14%) |
| Stops planned | 165 | 195 |
| Real place, not in our data | 0 of 165 (0%) | 65 of 195 (33%) |
| Couldn't confirm it exists | 0 of 165 (0%) | 15 of 195 (8%) |
| Closed at visit time (verified hours only) | 0 of 124 (0%) | 5 of 60 (8%) |
| Opening hours can't be verified | 41 of 165 (25%) | 135 of 195 (69%) |
| Trips over budget (known prices only) | 0 of 8 (0%) | 0 of 8 (0%) |
| Stops with a known price | 23 of 165 (14%) | 25 of 195 (13%) |
| Must-see sights included | 43 of 43 (100%) | 25 of 43 (58%) |

## How it was measured

- **Request:** the sample profile (`fixtures/sample.profile.json`), 2027-04-06 to 2027-04-08, in
  Barcelona, Berlin, London, Hyderabad, New York, Paris, Rome and Tokyo. Each city has a budget
  in its own currency. The profile's fixed 8 active hours are left out for both.
- **Plain LLM:** `openai/gpt-oss-20b` through Groq, temperature 0, asked on 2026-12-19. One
  answer per city. It was asked again only when a reply could not be read (7 of
  8 cities). Reasoning effort was medium, or low when a medium reply was refused
  (6 of 8 cities). Prompts and raw answers: `fixtures/compare/answers`. Earlier
  test runs, before the reply length limit was raised, gave unreadable replies that were not
  all kept. "Return to Hotel" is not scored as a stop.
- **Wanderwise:** the scheduler with the saved city data, without weather, street routing or
  the trained ranker, so the result is the same on every computer.
- **Names:** an LLM stop matches a place when its English or local name is the same, ignoring
  case, accents and punctuation. Every other name was checked one by one; each decision and its
  reason is in `fixtures/compare/name_matches.json`. A chain with no branch named, or a branch
  we don't have, counts as "not in our data" instead of being placed at the wrong address.
- **Closed:** the whole visit must be inside the opening hours. Only hours marked `known`
  count. Estimated hours, and places not found, are "can't be verified".
- **Walks:** only legs the plan says are walked, between two places found in the data. Straight
  line x 1.3 at 4.5 km/h for both, against the traveler's 20-minute limit.
- **Budget:** adds up only prices marked `known`.
- **Must-sees:** the same definition of famous sights as `optimizer/evaluate_must_sees.py`.
- **Times:** a stop counts once if it overlaps the one before, is outside the traveler's day, or
  starts too soon to get there (5 minutes of slack, low travel estimates).

## Limits

- **Wanderwise has a home advantage.** It plans from the same data the checker uses, so its
  places are always found and closed visits should be near zero by design. The must-see list is
  its own definition too. The walking and time rows are the fairest, but not free of this:
  Wanderwise plans with the same distance estimate and walking limit that the checker uses.
- **The data can be wrong.** A place can be open when OpenStreetMap says it is closed.
- **"Not in our data" is not a mistake by the LLM.** The place is real, but our map data has no
  record of it or leaves it out. "Couldn't confirm" does not prove a place is invented either.
- **The budget check is weak,** because few places have a known price.
- **Places not found skip some checks.** Their hours, price and walks can't be checked, which
  hides possible problems in the LLM's plans.
- **It is a small test:** one profile, one set of dates and one answer per city, from one small
  model. It says nothing about larger models, or chatbots that can search the web.
- **It does not measure taste.** A plan can pass every check and still be dull.
