# Explain empty days: plan

**Goal:** a trip to a small place says why some of its days are empty.

**Problem:** 3 days in Lis, Serbia gives one stop on Day 1; Days 2 and 3 only say
"Nothing scheduled this day." The planner knows it used every place, but never says so.

**Approach:** `schedule()` in `optimizer/scheduler.py` adds one sentence to the plan's
`warnings`, first in the list. The website already shows those above the days, so it needs no
change.

- Every matching place is already in the trip: say how many were found, which days are empty,
  and suggest a shorter trip or a bigger town.
- Places are left but none fits: say that instead, so the note is never wrong.
- A trip with no stops at all keeps its own message ("No attractions fit ...").

**Not chosen:** fetching places from towns nearby (a new feature), and a new box on the page
(the notes box is already there).

**Steps**

- [ ] Failing tests in `optimizer/tests/test_scheduler.py`: ran out of places, places left
      that don't fit, no note for a full trip
- [ ] The note in `schedule()`
- [ ] All checks, then plan Lis again in the browser
