# Central Park, the Met and MoMA in New York: plan

**Goal:** New York trips can include Central Park, the Metropolitan Museum of Art and MoMA.

**Problem:** the saved New York data covers 5 km around City Hall. Its northern edge
(40.7576) is just above Times Square, so all three places are outside it.

**Approach:** add the three places to `data/cities/new-york/`: `places.json`,
`descriptions.json`, `stop_walks.json`, and the count in `city.json`. They are the real
OpenStreetMap records (fetched 2026-12-25 from Overpass by Wikidata id: Q160409, Q160236,
Q188740, plus the bus stops around them), put through the same code as every other place
(`build_place`, `popularity`, `describe_places`, `stop_walk_minutes`).

**Opening hours of the two museums:** OpenStreetMap has them, but `parse_opening_hours` can't
read their holiday rules ("Nov Th[4] off"), and the usual fallback says open every day. The Met
is closed on Wednesdays. So the weekly part is used without the holidays:
`10:00-17:00; Fr-Sa 10:00-21:00; We off` and `Mo-Su 10:30-17:30; Sa 10:30-19:00`. It counts as
known, as it does for every place whose public-holiday (`PH`) rule the parser leaves out.
Marked as estimated, the two museums lost to smaller ones and were never planned.

**Limits:** the planner doesn't know the days they close for a holiday (for example
Thanksgiving and December 25). Their prices are the usual estimate for a museum (≈ $20).
Saving New York again (`ingest.save_city`) would drop the three places; the tests would fail
and say so.

**Not chosen:** fetching New York again with a bigger area. It replaces all 6,981 places,
changes every New York plan, and the free servers time out on it.

**Steps**

- [ ] Failing tests in `api/tests/test_destinations.py`: the places are there, a New York trip
      visits Central Park, an art lover gets the Met and MoMA, and the Met is never planned on
      a Wednesday
- [ ] The data
- [ ] All checks, then plan New York in the browser
