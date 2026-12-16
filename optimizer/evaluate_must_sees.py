"""Must-see recall: do plans include each city's famous sights?

For every saved city and a few kinds of traveler, plan a 3-day trip and count how many of
the city's must-sees for that traveler made it in. A must-see is one of the city's most
popular sights (food, drink and shops left out, one per spot) that matches an interest the
traveler did not skip, the same definition the scheduler uses (scheduler.must_sees).

Run it twice to compare: with the must-see guarantee (the default) and without it.

    uv run python -m optimizer.evaluate_must_sees
    uv run python -m optimizer.evaluate_must_sees --without-guarantee

It uses the trained ranker when models/ranker.txt exists (as the deployed app does),
otherwise the rule score. Weather is turned off so results do not depend on the forecast.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRIP_DAYS = 3
START = "2027-04-06"  # a Tuesday, outside the main holidays
END = "2027-04-08"

SKIP = {"art": 0, "architecture": 0, "nature": 0, "nightlife": 0, "shopping": 0}
SOME = {"art": 0.5, "architecture": 0.5, "nature": 0.5, "nightlife": 0.5, "shopping": 0.5}
TRAVELERS = {
    "history lover": {"history": 1, "food": 0, **SKIP},
    "food + history, rest skipped": {"food": 1, "history": 1, **SKIP},
    "food + history, rest some": {"food": 1, "history": 1, **SOME},
    "art + architecture": {
        "art": 1,
        "architecture": 1,
        "history": 0.5,
        "food": 0.5,
        "nature": 0,
        "nightlife": 0,
        "shopping": 0,
    },
}


def profile_for(interests: dict[str, float], walk: int = 20) -> dict:
    return {
        "interests": interests,
        "pace": 0.5,
        "max_walk_minutes": walk,
        "day_start": "09:30",
        "day_end": "22:00",
        "budget": {"total": 900, "currency": "EUR"},
        "dietary": [],
        "accessibility": [],
        "avoid": [],
    }


def evaluate(with_guarantee: bool = True) -> dict:
    os.environ["WANDERWISE_WEATHER"] = "0"
    from api.contracts import load_categories
    from ingest.catalog import load_city
    from optimizer import scheduler
    from optimizer.scoring import score

    # The truth always uses the real definition, even when the run switches it off.
    expected_must_sees = scheduler.must_sees
    if not with_guarantee:
        scheduler.must_sees = lambda *args, **kwargs: []  # the plans before the fix

    category_map = load_categories()["categories"]
    rows = []
    for city_dir in sorted((ROOT / "data" / "cities").iterdir()):
        if not (city_dir / "places.json").exists():
            continue
        city = load_city(city_dir.name)
        popularity = {p["id"]: float(p.get("popularity", 0.0)) for p in city.places}
        for label, interests in TRAVELERS.items():
            profile = profile_for(interests)
            candidates = {
                p["id"]
                for p in city.places
                if score(p, profile, category_map) > 0
                and scheduler.must_see_eligible(p, interests, category_map)
            }
            expected = expected_must_sees(city.places, candidates, popularity, TRIP_DAYS)
            if not expected:
                continue
            trip = scheduler.plan_itinerary(profile, {"name": city_dir.name}, START, END)
            planned = {item["place_id"] for day in trip["days"] for item in day["items"]}
            found = [pid for pid in expected if pid in planned]
            names = {p["id"]: p["name"] for p in city.places}
            rows.append(
                {
                    "city": city.name,
                    "traveler": label,
                    "expected": len(expected),
                    "found": len(found),
                    "missing": [names[pid] for pid in expected if pid not in planned],
                }
            )
    scheduler.must_sees = expected_must_sees  # leave the module as it was
    total_expected = sum(r["expected"] for r in rows)
    total_found = sum(r["found"] for r in rows)
    return {
        "with_guarantee": with_guarantee,
        "recall": total_found / total_expected if total_expected else 1.0,
        "found": total_found,
        "expected": total_expected,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--without-guarantee", action="store_true", help="measure the plans before the fix"
    )
    args = parser.parse_args()
    result = evaluate(with_guarantee=not args.without_guarantee)
    label = "with" if result["with_guarantee"] else "WITHOUT"
    print(
        f"Must-see recall {label} the guarantee: {result['recall']:.0%} "
        f"({result['found']} of {result['expected']} famous sights planned)\n"
    )
    for row in result["rows"]:
        missing = f"  missing: {', '.join(row['missing'])}" if row["missing"] else ""
        print(f"  {row['city']:16} {row['traveler']:30} {row['found']}/{row['expected']}{missing}")


if __name__ == "__main__":
    main()
