"""Which stops to drop when a day is too much ("day 2 is too tiring").

A fixed rule, no language model:
- about a third of the day's stops go, at least one, and never so many that fewer than two
  are left;
- a must-see, or a place the traveler picked, is never dropped;
- each time, the stop that frees the most time goes: its visit plus the travel it adds. Then
  the sum is done again, because the travel around the remaining stops has changed;
- meals go only when nothing else can, and between equals the less famous place goes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from optimizer.constraints import to_minutes
from optimizer.scheduler import MEAL_CATEGORIES

MIN_STOPS = 2


def stops_to_drop(
    items: list[dict[str, Any]],
    places: dict[str, dict[str, Any]],
    protected: set[str],
    travel: Callable[[str, str], float],
) -> list[str]:
    """Place ids to drop from a day's `items`, in the order chosen; empty when none may go.

    `places` is the city's data by id and `travel(a, b)` the minutes between two stops.
    """
    count = min(max(1, round(len(items) / 3)), len(items) - MIN_STOPS)
    left = list(items)
    dropped: list[str] = []

    def is_meal(pid: str) -> bool:
        categories = set(places.get(pid, {}).get("categories", []))
        return bool(categories) and categories <= MEAL_CATEGORIES

    def freed(index: int) -> float:
        """Minutes the day gets back without this stop."""
        ids = [item["place_id"] for item in left]
        here = ids[index]
        before = ids[index - 1] if index else None
        after = ids[index + 1] if index + 1 < len(ids) else None
        minutes = to_minutes(left[index]["end"]) - to_minutes(left[index]["start"])
        minutes += travel(before, here) if before else 0
        minutes += travel(here, after) if after else 0
        minutes -= travel(before, after) if before and after else 0
        return minutes

    while len(dropped) < count:
        allowed = [i for i, item in enumerate(left) if item["place_id"] not in protected]
        options = [i for i in allowed if not is_meal(left[i]["place_id"])] or allowed
        if not options:
            break
        best = min(
            options,
            key=lambda i: (
                -freed(i),
                float(places.get(left[i]["place_id"], {}).get("popularity", 0.0)),
                left[i]["place_id"],
            ),
        )
        dropped.append(left.pop(best)["place_id"])
    return dropped
