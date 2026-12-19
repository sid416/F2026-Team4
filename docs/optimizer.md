# Optimizer: how a trip is planned

Owner: Ram. Code: [`/optimizer`](../optimizer). Called by the API for `POST /plan`,
`POST /trips/{id}/feedback` and `GET /trips/{id}/suggestions`.

The optimizer turns a city's places and a traveler's profile into an hour-by-hour plan for
each day that actually works: every stop is open when the traveler arrives, walks stay under
their limit, the trip stays within budget, and the days follow their interests and pace.
It is deterministic code. No LLM chooses, orders or times a stop.

## Contract boundary

- **In:** a `TravelerProfile` ([schema](../contracts/traveler-profile.schema.json)), the
  city's `Place` list ([schema](../contracts/place.schema.json)) from `ingest.catalog.load_city`,
  travel legs from `ingest.catalog.travel_legs`, real walking times from OSRM street routing,
  the trained ranker from
  `ranker.model.get_scorer()` (when a model file exists), and the forecast from
  `ingest.catalog.trip_weather`.
- **Out:** an `Itinerary` ([schema](../contracts/itinerary.schema.json)). Every itinerary the
  optimizer returns is checked against the schema by the API.

## Files

| File | What it does |
|------|--------------|
| `scheduler.py` | `plan_itinerary()`, the adapter the API calls, and `schedule()`, which builds the days |
| `constraints.py` | opening hours (`available_visit`), meal and evening windows (`TIME_WINDOWS`), budget, rest after each stop, time helpers |
| `scoring.py` | the rule score of a place for a traveler, and the "why this stop" reason |
| `travel.py` | travel time and mode between two stops (walk or transit) |
| `suggest.py` | up to 5 places to swap in for a stop or add to a day |
| `routing.py` | real walking times for the plan's legs from OSRM, one request per day |
| `tests/` | `test_scheduler.py`, `test_suggest.py` and `test_routing.py` (run with `make test-py`) |

## The algorithm

The problem is a version of the **orienteering problem with time windows**: choose which
places to visit and in what order, so the trip is as good as possible while every visit fits
its opening hours, the travel between stops and the day's time. It is NP-hard, so the
optimizer uses a **greedy insertion heuristic**: fast (about 0.2 s for a 3-day trip in Rome's
4,300 places), and every choice can be explained to the traveler.

### 1. Candidates

A place is left out when it is:

- rejected by the traveler (feedback "Remove"), or in their `avoid` list (by id or category);
- closed to visitors by its name: a jail, prison, police station, hospital, graveyard or
  crematorium (`is_not_a_sight`; PR #58). OpenStreetMap tags some of these as landmarks, so
  they would otherwise match history and architecture. Former prisons that are museums or
  memorials stay in;
- priced in another currency than the city's (it cannot be added to the trip total);
- a match for none of the traveler's interests (rule score 0), unless the traveler picked it.

### 2. Quality of a place

`scoring.score()` gives each candidate a **rule score** from 0 to 1:

```
0.75 x (weight of the traveler's strongest interest this place matches)
+ 0.15 x (rating / 5)
+ 0.10 x ((1 - novelty) x popularity + novelty x (1 - popularity))
```

The interest term uses the strongest matching interest, not a sum, so a place tagged with many
categories does not beat a place that fits the traveler's top interest. `novelty_appetite`
moves the last term from popular places to hidden gems.

### 3. Shortlist

Only the best 300 places are scheduled (`MAX_CANDIDATES`): it keeps the travel matrix small
(about 90,000 legs). They are taken **in turn from each interest** (`_shortlist`). A plain top
300 by score can be all one kind: in Rome, a food lover's top 300 were all restaurants, so
sights never reached the scheduler. Places the traveler picked are always kept.

### 4. The trained ranker

When `get_scorer()` returns a model, its score decides how good each shortlisted place is. A
learning-to-rank model's raw scores only mean something relative to each other, so they are
turned into a rank percentile from 0 (worst) to 1 (best) (`_ranker_quality`) that the
penalties below can be weighed against. Without a model (it is not committed; `make train`
builds it), the rule score is used. Either way, the **match** shown to the traveler, and the
itinerary's `score`, stay on the rule score's 0-1 scale.

### 5. Filling each day

Each day starts at `day_start`. The optimizer repeatedly looks at every unused candidate and
keeps those that still fit:

- **within budget** for the rest of the trip;
- **reachable**: `travel.py` gives the minutes from the previous stop. A walk is used while it
  fits `max_walk_minutes`, otherwise transit;
- **open**: `available_visit` finds the earliest start, after arriving, inside the place's
  hours for that weekday, with the whole visit (`typical_duration_minutes`) before closing.
  `known` and `inferred` hours are both followed; `unknown` hours are allowed but penalized;
- **at the right time of day** (`TIME_WINDOWS`): a restaurant may only start 12:00-14:30 or
  19:00-21:30, a bar from 18:00, a nightclub from 21:00. This applies to places that are only
  these categories, so a market with bars is not limited;
- **within the day's active time** (`daily_active_minutes`): `daily_active_hours` when the
  traveler set it, otherwise a share of the day between `day_start` and `day_end`, from 80% for
  a fully relaxed traveler to all of it for a packed one, and at least 8 hours when the day is
  that long. When the day runs to 20:00 or later, 150 minutes are kept for the evening (`EVENING_RESERVE`), so daytime stops cannot use
  up the time for dinner or a bar;
- **one lunch and one dinner** at most a day.

Each option gets a **utility**, and the highest wins:

```
utility = quality
          - mix penalty          (0.2 x how far over its share the interest would go,
                                  + 0.08 x stops for that interest already today)
          + meal bonus           (0.25 for a restaurant at lunch or dinner, instead of the mix penalty)
          - hours penalty        (known 0, inferred 0.1, unknown 0.2)
          - 0.0005 x travel minutes
          - 0.0002 x minutes waiting for it to open
          - 0.35 if rain is likely that day and the place is outdoors
          + 2.0 if the traveler picked it (swap, add, undo a removal)
```

- **Interest mix.** Over the trip, each interest should get a share of stops in proportion to
  its weight (art 0.5 gets about half as many stops as history 1.0). A stop counts towards
  whichever of its interests is furthest below its share, so a museum can count as art once
  history has enough.
- **Starting soon.** Options that can start within 60 minutes are preferred
  (`MAX_PREFERRED_WAIT`), so the afternoon is filled before the plan jumps ahead to a bar at
  18:00.
- After each stop, a relaxed traveler gets up to 30 minutes of rest (`rest_minutes`:
  `30 x (1 - pace)`), so `pace` changes how full a day is. A day has at most 10 stops.

The day ends when nothing else fits. The next day starts from the same candidates, minus
everything already visited.

### 6. Places the traveler picked

Places in the profile's feedback `accepted` list (a swap, an added place, an undone removal)
are **must-visit**: kept even if they match no interest, never cut by the shortlist, and worth
+2.0, which outweighs every penalty, so they take the first slot where they fit. On a swap,
the API passes `must_visit_on` = {new place: day of the stop it replaces}; the place waits for
that day and goes on a later day only if that day has no room. A picked place never breaks
opening hours, the budget or the walking limit; if it fits nowhere, a warning names it.

### 7. Each stop and the trip

Each stop carries its start and end, the travel from the previous stop (with the walking part
of a transit ride), its location (`lat`/`lon`, for the day map), its cost and
`cost_confidence` (the website shows "Free", "≈ €25" or "Price unknown"), the opening hours
for that day, its hours confidence, and a reason such as "Matches your interests in history
and architecture." (the website reads this wording to pick each stop's icon).

The trip carries the total cost (in the city's currency), the walking minutes, each day's
weather, and **warnings** for anything the traveler should know: estimated travel times,
estimated or unverified hours, estimated or unknown prices, a budget typed in another
currency (not applied; there is no exchange-rate source), dietary or accessibility needs that
cannot be checked yet, rain on a day, a picked place that did not fit, and places left out.

## Re-planning after feedback

`POST /trips/{id}/feedback` re-plans **only the day that changed**: the day of a removed or
swapped-out stop, or the `date` sent with an added place. Every other day comes back exactly
as the traveler saw it (`keep_days`). Kept days are counted first, so the re-planned day
never repeats a kept place, overspends the budget or unbalances the interest mix. On the
re-planned day, the stops the traveler did not remove stay (+1.0, so they outweigh every
penalty), and only the gap is filled; their order may change to fit the new stop. A place
the traveler just picked (+2.0) still comes first: when an add goes into a full day, the
weakest kept stop makes room, and a warning names it ("To make room for the place you
picked, ... no longer fits that day").

An add or an undo that names no day re-plans the whole trip, as before. A kept day holding
a rejected place, or a place no longer in the city's data, is re-planned too.

## Suggestions (`suggest.py`)

`GET /trips/{id}/suggestions?replace=<place_id>` or `?date=<YYYY-MM-DD>` returns up to 5
places, best first. They are ranked **the same way as planning**: the same candidates and
shortlist, the trained ranker when there is one, and the same hours penalty. Then, by fit for
that moment:

- 0.5 less for a place closed all that day (pushed down, not out: on a Monday of closed
  museums, something is still offered);
- up to 0.4 less for distance from the stop being replaced, or from the middle of that day's
  stops (0.08 per km);
- 0.35 less for an outdoor place when rain is likely that day.

Places already in the trip, rejected, avoided or closed to visitors are never suggested.
Choosing one goes through `POST /trips/{id}/feedback`, which schedules it as above.

## Travel times

**While planning**, `travel.py` uses the Data team's legs (`ingest.catalog.travel_legs`): a
walk is the straight-line distance x 1.3 at 4.5 km/h (checked against OSRM foot routing in
[routing-spike.md](routing-spike.md): about 2 minutes off per walkable leg), and transit is a
ride estimate plus the real walk to and from the nearest stop. Without legs, `travel.py`
estimates the same walk and transit at 20 km/h plus 10 minutes.

**After planning**, `routing.py` replaces the estimated walks with real ones from OSRM street
routing (TS-09). Routing every candidate pair would be about 90,000 legs, far too many for a
public server, so it asks only for the legs the plan uses: **one OSRM `/table` request per
day**, with that day's stops (at most 10). Each day is then re-timed. A day changes only when
every stop still fits: each routed walk stays within the traveler's limit, every visit still
fits its opening hours and meal or evening windows, and the day's active time. Otherwise that
day keeps its estimates.

- The server is `WANDERWISE_OSRM_URL` (default `https://routing.openstreetmap.de/routed-foot`,
  the foot profile the routing spike used). An answer that implies walking faster than
  8 km/h is rejected, because it means the server is not routing on foot.
- A slow (over 3 s), unreachable or failing server never stops or breaks a plan: the
  estimates stay, and a server that fails once is not asked again for the other days.
  Answers are cached, so re-planning the same day does not ask again.
- When every walk is routed, the "Some travel times are estimates" warning goes, or becomes
  "Walking times come from street routing (OSRM); transit times are estimates" when the trip
  has transit. Transit stays an estimate: OSRM has no timetables.
- `WANDERWISE_ROUTING=0` turns routing off; the test suite does, so no test reaches a server.

Replayed with the real OSRM answer saved by the routing spike (25 Rome places), a two-day
plan's walks changed from 23, 17, 25 and 33 estimated minutes to 28, 20, 29 and 31 real ones,
and the later stops moved by 2 to 8 minutes.

## Results

Measured on the committed Rome snapshot (4,300 places) for six travelers (art, food, nature,
history + architecture, nightlife + shopping, and the website's default mix), each a 3-day
trip with a EUR 120 budget and a 20-minute walk limit. The naive baseline takes the top places
by rule score, four a day, back to back from 09:00, with no checks: roughly what the API's
Sprint 1 placeholder did.

| | Optimizer | Naive baseline |
|---|---|---|
| Stops planned | 123 | 72 |
| Stops visited while closed | **0** | 22 (31%) |
| Walks longer than the traveler's limit | **0** | 40 (56%) |
| Trips over budget | **0 of 6** | 3 of 6 (up to EUR 241) |
| Stops matching the traveler's interests | 100% | 100% |

Different travelers get different trips: the five single-interest travelers share 2% of
their places on average (8% at most). Planning a 3-day trip takes about 0.2 s.

## Tests

`optimizer/tests/` (70 tests) covers the budget, closed days, opening hours (known and
estimated), the walking limit, no repeated places, multi-day trips, avoided and rejected
places, keeping the trip id on a re-plan, the interest mix and the strongest interest,
reasons, meal and evening windows, the ranker deciding the order and the fallback without
one, currency handling, price labels and warnings, dietary warnings, weather, picked places,
suggestions, places closed to visitors, re-planning only the changed day, routed walking times (a fake OSRM answer: re-timing,
the walking limit, closing time, transit, a server that is down, slow or routing at car
speed), and that every itinerary matches the contract.
The API tests (`api/tests/test_trips.py`) cover the same paths through the endpoints.

## Known limits

- **Greedy, not optimal.** A choice is never revisited, so a plan can be a little worse than
  the best one. A local search after each day (2-opt reordering, swaps) is a possible next
  step.
- **Transit times are estimates.** Walks are routed by OSRM; transit has no timetable data.
- **Routed times are checked after planning, not during it.** A day whose real walks no
  longer fit keeps its estimates instead of being re-planned around them.
- **Dietary needs and accessibility** cannot be checked: the place data has no menu or
  step-free information, so the plan only warns.
- **An add or an undo without a day re-plans the whole trip.** Removing or swapping a stop
  re-plans only its day; an add does too when the website sends its `date`.
- **No exchange rates.** A budget in another currency than the city's is not applied.
- **One weekly pattern of hours.** Holidays and seasonal hours are not modelled.
