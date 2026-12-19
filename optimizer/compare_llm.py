"""Wanderwise against a plain LLM: the same trips, scored by the same checker.

For each saved city, the same 3-day request (sample profile, fixed dates) is planned twice:
by Wanderwise, and by a language model that gets only the request, with no place data and no
tools, like asking a chatbot. One checker then scores both plans.

    uv run python -m optimizer.compare_llm           # offline: score, write docs/comparison.md
    uv run python -m optimizer.compare_llm --review  # offline: names that still need checking
    uv run python -m optimizer.compare_llm --fetch   # asks Groq; needs GROQ_API_KEY

The model's answers are saved in fixtures/compare/answers with the prompt, model, temperature
and date, so the comparison never needs the network. Names that do not match the map data
exactly are checked by hand; each decision is in fixtures/compare/name_matches.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import requests
from jsonschema import Draft202012Validator

from ai.llm import DEFAULT_GROQ_MODEL, GroqLLM, LLMError, LLMUnavailable
from ingest.to_place import normalize_name
from optimizer.constraints import date_range, to_minutes
from optimizer.travel import distance_km

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "compare"
ANSWERS = FIXTURES / "answers"
FAILED = FIXTURES / "failed"  # replies that could not be read, to see why
NAME_MATCHES = FIXTURES / "name_matches.json"
OUTPUT = ROOT / "docs" / "comparison.md"

LLM_LABEL = "plain LLM (gpt-oss-20b via Groq)"
START, END = "2027-04-06", "2027-04-08"  # Tuesday to Thursday, as in evaluate_must_sees

# Wanderwise does not convert currencies, so each city gets a round budget in its own money.
# (The sample profile's 1,200 EUR would simply be ignored outside the euro cities.)
CITIES = {
    "barcelona": ("Barcelona, Spain", 1200, "EUR"),
    "berlin": ("Berlin, Germany", 1200, "EUR"),
    "greater-london": ("London, United Kingdom", 1000, "GBP"),
    "hyderabad": ("Hyderabad, India", 120000, "INR"),
    "new-york": ("New York, United States", 1300, "USD"),
    "paris": ("Paris, France", 1200, "EUR"),
    "rome": ("Rome, Italy", 1200, "EUR"),
    "tokyo": ("Tokyo, Japan", 200000, "JPY"),
}

# Both plans get this much slack before a stop counts as starting too soon after the last one.
TIME_TOLERANCE = 5
MAX_ATTEMPTS = 3
# Groq allows only 1,024 tokens by default. This model reasons before it answers, so with the
# default every reply came back empty. 6,000 plus the prompt fits the 8,000 a minute allowed.
MAX_COMPLETION_TOKENS = 6000
DEFAULT_EFFORT, FALLBACK_EFFORT = "medium", "low"
# Groq's free tier limits tokens per minute.
RATE_LIMIT_WAIT = 65
RATE_LIMIT_RETRIES = 5

NO_MATCH = "no match"
MATCHED, REAL, UNCONFIRMED, UNREVIEWED = "matched", "real", "unconfirmed", "unreviewed"
NOT_A_PLACE = "not a place"  # "Return to Hotel": left out of the score

_TIME = {"type": "string", "pattern": r"^\d{1,2}:\d{2}$"}
ANSWER_SCHEMA = {
    "type": "object",
    "required": ["days"],
    "properties": {
        "days": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["date", "stops"],
                "properties": {
                    "date": {"enum": date_range(START, END)},
                    "stops": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["name", "start", "end"],
                            "properties": {
                                "name": {"type": "string", "minLength": 1},
                                "local_name": {"type": ["string", "null"]},
                                "start": _TIME,
                                "end": _TIME,
                                "travel_mode": {"type": ["string", "null"]},
                            },
                        },
                    },
                },
            },
        }
    },
}


# ---- The request -----------------------------------------------------------------------


def profile_for(city: str) -> dict[str, Any]:
    """The sample profile with a budget in the city's own currency. Its fixed 8 active hours
    are left out, as the website does now, so the day length comes from the day and pace."""
    profile = json.loads((ROOT / "fixtures" / "sample.profile.json").read_text(encoding="utf-8"))
    profile.pop("daily_active_hours", None)
    _, total, currency = CITIES[city]
    profile["budget"] = {"total": total, "currency": currency}
    return profile


def prompt_for(city: str) -> list[dict[str, str]]:
    """What the plain LLM is asked: the same request Wanderwise gets, and the reply format."""
    profile = profile_for(city)
    name, total, currency = CITIES[city]
    interests = ", ".join(f"{k} {v}" for k, v in profile["interests"].items())
    days = ", ".join(f"{date.fromisoformat(d):%A} {d}" for d in date_range(START, END))
    request = f"""Plan a 3-day trip to {name} for one traveler.

Days: {days}
Each day runs from {profile["day_start"]} to {profile["day_end"]}.
Interests (0 = none, 1 = strongest): {interests}
Pace (0 = very relaxed, 1 = packed): {profile["pace"]}
Longest walk between two stops: {profile["max_walk_minutes"]} minutes
Budget for the whole trip (entry tickets and meals): {total} {currency}
Dietary needs: {", ".join(profile["dietary"]) or "none"}

Use real, specific places, including for meals. Only plan a stop when the place is open, and
leave time to travel between stops.

Reply with JSON only, in this shape:
{{"days": [{{"date": "{START}", "stops": [{{"name": "name in English",
"local_name": "name in the local language, as on a map", "start": "HH:MM", "end": "HH:MM",
"travel_mode": "none, walk, transit or taxi", "price": 0}}]}}]}}

travel_mode is how the traveler gets there from the previous stop ("none" for the first stop
of a day). price is the estimated cost for one person in {currency}."""
    return [
        {"role": "system", "content": "You are a travel planner."},
        {"role": "user", "content": request},
    ]


# ---- Asking the model (the only part that uses the network) -----------------------------


class NoReadablePlan(LLMError):
    """Every attempt failed; `attempts` says why."""

    def __init__(self, attempts: list[dict[str, Any]]):
        super().__init__(f"no readable plan after {len(attempts)} attempts.")
        self.attempts = attempts


def read_answer(raw: str) -> Any:
    """The reply as data, without wrapping that changes nothing in the plan: a list around
    the whole reply, or empty text between the days."""
    data = json.loads(raw)
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if isinstance(data, dict) and isinstance(data.get("days"), list):
        data = {**data, "days": [day for day in data["days"] if day != ""]}
    return data


def answer_problems(raw: str) -> list[str]:
    """Why a reply cannot be read as a plan; empty when it can. Only its format is judged."""
    try:
        data = read_answer(raw)
    except ValueError as exc:
        return [f"not valid JSON: {exc}"]
    errors = Draft202012Validator(ANSWER_SCHEMA).iter_errors(data)
    problems = [f"{'/'.join(map(str, e.path)) or 'reply'}: {e.message[:200]}" for e in errors]
    if not problems and sorted(d["date"] for d in data["days"]) != date_range(START, END):
        problems.append(f"expected one entry for each of {date_range(START, END)}")
    return problems


def retry_note(problems: list[str]) -> str:
    return (
        "Your last reply could not be read: "
        + "; ".join(problems[:5])
        + ". Send the whole plan again as JSON in the shape I described."
    )


def _attempt(effort: str, note: str | None, raw: str | None, problems: list[str]) -> dict:
    return {
        "reasoning_effort": effort,
        "added_to_prompt": note,
        "problems": problems,
        "raw": raw,
    }


def answer_of(record: dict[str, Any]) -> dict[str, Any]:
    """The plan that is scored: the first reply that could be read."""
    return read_answer(record["attempts"][record["used_attempt"] - 1]["raw"])


def ask(city: str, api_key: str, *, post=requests.post, sleep=time.sleep) -> dict[str, Any]:
    """The model's plan for a city, with a record of exactly what was sent.

    It is asked again only when a reply cannot be read, never because a plan is poor. Every
    reply is kept in `attempts`.
    """
    sent: dict[str, Any] = {}

    def recording_post(url, *, json, headers, timeout):
        # Only the body is recorded: the headers carry the API key.
        json = {**json, "max_completion_tokens": MAX_COMPLETION_TOKENS, "reasoning_effort": effort}
        sent["body"] = json
        response = post(url, json=json, headers=headers, timeout=timeout)
        sent["error"] = response.text if response.status_code != 200 else None
        return response

    llm = GroqLLM(DEFAULT_GROQ_MODEL, api_key=api_key, post=recording_post)
    prompt = prompt_for(city)
    note: str | None = None  # what a retry adds to the prompt
    attempts: list[dict[str, Any]] = []
    effort = DEFAULT_EFFORT
    waits = 0
    while len(attempts) < MAX_ATTEMPTS:
        try:
            extra = [{"role": "user", "content": note}] if note else []
            raw = llm.chat([*prompt, *extra])
        except LLMUnavailable:
            raise
        except LLMError as exc:
            if "HTTP 429" in str(exc) and waits < RATE_LIMIT_RETRIES:
                waits += 1
                print(f"  rate limit, waiting {RATE_LIMIT_WAIT} s", flush=True)
                sleep(RATE_LIMIT_WAIT)
                continue
            # Groq itself refuses a reply that is not JSON (HTTP 400).
            if "HTTP 400" in str(exc) and "JSON" in str(exc):
                # Its full error holds the model's unfinished reply.
                attempts.append(_attempt(effort, note, sent["error"], [str(exc)]))
                effort = FALLBACK_EFFORT  # less thinking leaves more room for the answer
                continue
            raise
        problems = answer_problems(raw)
        attempts.append(_attempt(effort, note, raw, problems))
        if not problems:
            return {
                "label": LLM_LABEL,
                "city": city,
                "model": sent["body"]["model"],
                "temperature": sent["body"]["temperature"],
                "reasoning_effort": effort,
                "max_completion_tokens": MAX_COMPLETION_TOKENS,
                "fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "prompt": prompt,
                "used_attempt": len(attempts),
                "attempts": attempts,
            }
        note = retry_note(problems)
    raise NoReadablePlan(attempts)


def fetch(refetch: bool = False) -> int:
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        print("GROQ_API_KEY is not set in this window, so nothing was asked.", file=sys.stderr)
        return 1
    ANSWERS.mkdir(parents=True, exist_ok=True)
    unread = []
    for city in CITIES:
        path = ANSWERS / f"{city}.json"
        if path.exists() and not refetch:
            print(f"{city}: already saved")
            continue
        print(f"{city}: asking {DEFAULT_GROQ_MODEL}...", flush=True)
        try:
            record = ask(city, api_key)
        except NoReadablePlan as exc:
            FAILED.mkdir(parents=True, exist_ok=True)
            failed = FAILED / f"{city}.json"
            _write(failed, json.dumps(exc.attempts, ensure_ascii=False, indent=2) + "\n")
            print(f"{city}: {exc}", file=sys.stderr)
            for number, attempt in enumerate(exc.attempts, 1):
                print(f"  attempt {number}: {'; '.join(attempt['problems'][:3])}", file=sys.stderr)
            print(f"  replies saved in {failed.relative_to(ROOT)}", file=sys.stderr)
            unread.append(city)
            continue
        except LLMError as exc:
            print(f"{city}: {exc}\nRun the same command again to continue.", file=sys.stderr)
            return 1
        _write(path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        (FAILED / f"{city}.json").unlink(missing_ok=True)
        print(f"{city}: saved ({len(record['attempts'])} attempt(s))", flush=True)
    if unread:
        print(f"Still missing: {', '.join(unread)}.", file=sys.stderr)
        return 1
    print("All answers are saved in fixtures/compare/answers.")
    return 0


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


# ---- Both plans in one shape -----------------------------------------------------------


@dataclass
class Stop:
    """One stop of either plan. `place` is the map record, None when it was not found."""

    day: str
    name: str
    start: int | None  # minutes after midnight; None when the time does not exist (25:10)
    end: int | None
    mode: str  # none | walk | transit | taxi, from the previous stop
    place: dict[str, Any] | None = None
    found: str = MATCHED  # matched | real | unconfirmed | unreviewed
    also: str | None = None  # id of a must-see this stop visits under another record
    outside: bool = False  # only seen from the street, so opening hours do not apply


def _minutes(text: str) -> int | None:
    hour, minute = map(int, text.split(":"))
    return hour * 60 + minute if hour < 24 and minute < 60 else None


def _mode(text: str | None) -> str:
    """The LLM's travel mode as none, walk, taxi or transit (metro, bus, tram, ferry...)."""
    words = (text or "none").lower()
    if words in ("none", "", "n/a", "start"):
        return "none"
    if "walk" in words or "foot" in words:
        return "walk"
    return "taxi" if any(w in words for w in ("taxi", "cab", "uber", "car")) else "transit"


class NameMatcher:
    """Finds the map record for a place the LLM named.

    A decision made by hand wins. Otherwise the English or local name must equal a record's
    name, ignoring case, accents and punctuation; when several share it, the most popular.
    There is no fuzzy matching, which would pair different places with similar names.
    """

    def __init__(self, city: str, places: list[dict], decisions: list[dict]):
        self.by_id = {p["id"]: p for p in places}
        self.decisions = {
            normalize_name(d["llm_name"]): d for d in decisions if d["city"] == city
        }
        self.by_name: dict[str, dict] = {}
        for place in sorted(places, key=lambda p: (p.get("popularity", 0.0), p["id"])):
            self.by_name[normalize_name(place["name"])] = place

    def find(self, name: str, local_name: str | None = None) -> tuple[dict | None, str]:
        decision = self.decisions.get(normalize_name(name))
        if decision:
            if decision["match"] != NO_MATCH:
                return self.by_id[decision["match"]], MATCHED
            return None, decision["exists"]
        hits = [
            self.by_name[key]
            for key in (normalize_name(name), normalize_name(local_name or ""))
            if key and key in self.by_name
        ]
        if hits:
            return max(hits, key=lambda p: p.get("popularity", 0.0)), MATCHED
        return None, UNREVIEWED

    def extras(self, name: str) -> tuple[str | None, bool]:
        """(also_visits, outside) from the decision. The Louvre needs the first: it is in the
        data twice, as a museum and as the palace that is on the must-see list."""
        decision = self.decisions.get(normalize_name(name), {})
        return decision.get("also_visits"), decision.get("outside", False)


def raw_stops(answer: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(date, stop) for every stop of the LLM's answer, in day order."""
    days = sorted(answer["days"], key=lambda d: d["date"])
    return [(day["date"], stop) for day in days for stop in day["stops"]]


def llm_stops(answer: dict[str, Any], matcher: NameMatcher) -> list[Stop]:
    stops = []
    for day, raw in raw_stops(answer):
        place, found = matcher.find(raw["name"], raw.get("local_name"))
        if found == NOT_A_PLACE:
            continue
        start, end = _minutes(raw["start"]), _minutes(raw["end"])
        mode = _mode(raw.get("travel_mode"))
        extras = matcher.extras(raw["name"])
        stops.append(Stop(day, raw["name"], start, end, mode, place, found, *extras))
    return stops


def wanderwise_stops(itinerary: dict[str, Any], places: list[dict]) -> list[Stop]:
    by_id = {p["id"]: p for p in places}
    return [
        Stop(
            day["date"],
            item["name"],
            _minutes(item["start"]),
            _minutes(item["end"]),
            item["travel_from_prev"]["mode"],
            by_id[item["place_id"]],
        )
        for day in itinerary["days"]
        for item in day["items"]
    ]


# ---- The checker: the same for both plans ----------------------------------------------


@dataclass
class Result:
    stops: int = 0
    real_not_in_data: int = 0
    unconfirmed: int = 0
    hours_known: int = 0
    closed: int = 0
    walks: int = 0
    long_walks: int = 0
    prices_known: int = 0
    known_cost: float = 0.0
    trips: int = 1
    over_budget: int = 0
    must_sees: int = 0
    must_sees_planned: int = 0
    impossible: int = 0
    details: list[str] = field(default_factory=list)

    def __add__(self, other: Result) -> Result:
        return Result(**{k: getattr(self, k) + getattr(other, k) for k in vars(self)})


def walk_minutes(a: dict, b: dict) -> float:
    """Straight line x 1.3 at 4.5 km/h, the estimate Wanderwise plans with."""
    return distance_km(a, b) * 1.3 / 4.5 * 60


def travel_minutes(a: dict, b: dict, mode: str) -> float:
    """A low estimate, so only clearly impossible gaps count: a ride is never slower than
    walking, and a taxi has no waiting time."""
    walk = walk_minutes(a, b)
    if mode == "walk":
        return walk
    ride = distance_km(a, b) * 1.4 / 20 * 60
    return min(walk, ride if mode == "taxi" else ride + 10)


def is_open(place: dict, day: str, start: int, end: int) -> bool:
    """True when the whole visit is inside one of the day's opening windows."""
    windows = place["hours"].get(date.fromisoformat(day).strftime("%a").lower()) or []
    return any(to_minutes(o) <= start and end <= to_minutes(c) for o, c in windows)


def time_problem(stop: Stop, previous: Stop | None, day_start: int, day_end: int) -> str | None:
    """Why this stop's times cannot work, or None. At most one problem per stop."""
    if stop.start is None or stop.end is None or stop.end <= stop.start:
        return "times that do not exist"
    if stop.start < day_start or stop.end > day_end:
        return "outside the traveler's day"
    if previous is None or previous.end is None:
        return None
    gap = stop.start - previous.end
    if gap < 0:
        return "overlaps the stop before"
    if stop.place and previous.place:
        needed = travel_minutes(previous.place, stop.place, stop.mode)
        if gap + TIME_TOLERANCE < needed:
            return f"{gap} min to get there, needs about {needed:.0f}"
    return None


def check(stops: list[Stop], profile: dict[str, Any], must_see_ids: list[str]) -> Result:
    """Score one 3-day plan. Every rule treats both planners the same."""
    result = Result(stops=len(stops), must_sees=len(must_see_ids))
    day_start, day_end = to_minutes(profile["day_start"]), to_minutes(profile["day_end"])
    previous: Stop | None = None
    for stop in stops:
        if previous is not None and previous.day != stop.day:
            previous = None
        where = f"{stop.day} {stop.name}"

        problem = time_problem(stop, previous, day_start, day_end)
        if problem:
            result.impossible += 1
            result.details.append(f"impossible time: {where}: {problem}")

        if stop.place is None:
            result.real_not_in_data += stop.found == REAL
            result.unconfirmed += stop.found == UNCONFIRMED
        else:
            hours_count = stop.place["hours"]["confidence"] == "known" and not stop.outside
            if hours_count and None not in (stop.start, stop.end):
                result.hours_known += 1
                if not is_open(stop.place, stop.day, stop.start, stop.end):
                    result.closed += 1
                    result.details.append(f"closed: {where}")
            if stop.place["cost"]["confidence"] == "known":
                result.prices_known += 1
                result.known_cost += float(stop.place["cost"]["amount"])
            if previous is not None and previous.place and stop.mode == "walk":
                result.walks += 1
                walk = round(walk_minutes(previous.place, stop.place))
                if walk > profile["max_walk_minutes"]:
                    result.long_walks += 1
                    result.details.append(f"long walk: {where}: {walk} min")
        previous = stop

    visited = {stop.place["id"] for stop in stops if stop.place} | {s.also for s in stops}
    result.must_sees_planned = len(visited & set(must_see_ids))
    result.over_budget = int(result.known_cost > profile["budget"]["total"])
    return result


# ---- Running it ------------------------------------------------------------------------


def famous_ids(places: list[dict], profile: dict, category_map: dict) -> list[str]:
    """The same famous sights as evaluate_must_sees: the scheduler's own definition."""
    from optimizer.scheduler import must_see_eligible, must_sees
    from optimizer.scoring import score

    candidates = {
        p["id"]
        for p in places
        if score(p, profile, category_map) > 0
        and must_see_eligible(p, profile["interests"], category_map)
    }
    popularity = {p["id"]: float(p.get("popularity", 0.0)) for p in places}
    return must_sees(places, candidates, popularity, len(date_range(START, END)))


def wanderwise_plan(city: Any, profile: dict, category_map: dict) -> dict[str, Any]:
    """The planner without weather, street routing or the trained ranker (they need the
    network or a file that is not in the repository), so every computer gets the same plan."""
    from ingest.catalog import travel_legs
    from optimizer.scheduler import schedule

    return schedule(
        places=city.places,
        profile=profile,
        dates=date_range(START, END),
        travel_matrix=lambda chosen: travel_legs(chosen, int(profile["max_walk_minutes"])),
        category_map=category_map,
        destination=city.destination,
        trip_id="comparison",
    )


def load_decisions() -> list[dict[str, Any]]:
    if not NAME_MATCHES.exists():
        return []
    return json.loads(NAME_MATCHES.read_text(encoding="utf-8"))


def compare() -> dict[str, Any]:
    """Both results per city, the names still to check, and the saved answers."""
    from api.contracts import load_categories
    from ingest.catalog import load_city

    category_map = load_categories()["categories"]
    decisions = load_decisions()
    rows, unreviewed, records = {}, [], {}
    for key in CITIES:
        record = json.loads((ANSWERS / f"{key}.json").read_text(encoding="utf-8"))
        records[key] = record
        city = load_city(key)
        profile = profile_for(key)
        famous = famous_ids(city.places, profile, category_map)
        answer = answer_of(record)
        matcher = NameMatcher(key, city.places, decisions)
        theirs = llm_stops(answer, matcher)
        unreviewed += [
            (key, raw["name"], raw.get("local_name"))
            for _, raw in raw_stops(answer)
            if matcher.find(raw["name"], raw.get("local_name"))[1] == UNREVIEWED
        ]
        ours = wanderwise_stops(wanderwise_plan(city, profile, category_map), city.places)
        rows[key] = (check(ours, profile, famous), check(theirs, profile, famous))
    return {"rows": rows, "unreviewed": unreviewed, "records": records}


def _of(count: int, total: int) -> str:
    return f"{count} of {total}" + (f" ({count / total:.0%})" if total else "")


def table(ours: Result, theirs: Result) -> str:
    def row(label: str, cell) -> str:
        return f"| {label} | {cell(ours)} | {cell(theirs)} |"

    return "\n".join(
        [
            f"| Check | Wanderwise | {LLM_LABEL} |",
            "|---|---|---|",
            row("Walks over the traveler's limit", lambda r: _of(r.long_walks, r.walks)),
            row("Overlapping or impossible times", lambda r: _of(r.impossible, r.stops)),
            row("Stops planned", lambda r: str(r.stops)),
            row("Real place, not in our data", lambda r: _of(r.real_not_in_data, r.stops)),
            row("Couldn't confirm it exists", lambda r: _of(r.unconfirmed, r.stops)),
            row(
                "Closed at visit time (verified hours only)",
                lambda r: _of(r.closed, r.hours_known),
            ),
            row(
                "Opening hours can't be verified",
                lambda r: _of(r.stops - r.hours_known, r.stops),
            ),
            row("Trips over budget (known prices only)", lambda r: _of(r.over_budget, r.trips)),
            row("Stops with a known price", lambda r: _of(r.prices_known, r.stops)),
            row("Must-see sights included", lambda r: _of(r.must_sees_planned, r.must_sees)),
        ]
    )


def totals(rows: dict[str, tuple[Result, Result]]) -> tuple[Result, Result]:
    ours, theirs = Result(trips=0), Result(trips=0)
    for a, b in rows.values():
        ours, theirs = ours + a, theirs + b
    return ours, theirs


def report(result: dict[str, Any]) -> str:
    records = list(result["records"].values())
    fetched = sorted({r["fetched_at"][:10] for r in records})
    when = fetched[0] if len(fetched) == 1 else f"{fetched[0]} to {fetched[-1]}"
    low = sum(r["reasoning_effort"] == FALLBACK_EFFORT for r in records)
    retried = sum(r["used_attempt"] > 1 for r in records)
    models = ", ".join(sorted({r["model"] for r in records}))
    temperatures = ", ".join(sorted({str(r["temperature"]) for r in records}))
    ours, theirs = totals(result["rows"])
    return f"""# Wanderwise and a plain LLM, compared

Written by `uv run python -m optimizer.compare_llm`. Do not edit by hand.

The same trip request, planned by Wanderwise and by a language model with no place data and no
tools, then scored by the same checker. Totals for {len(records)} cities, 3 days each.

**The clearest difference is getting around.** Of the plain LLM's walks that could be checked,
{_of(theirs.long_walks, theirs.walks)} are over the traveler's 20-minute limit, against
{_of(ours.long_walks, ours.walks)} for Wanderwise. {_of(theirs.impossible, theirs.stops)}
LLM stops have overlapping or impossible times, against {_of(ours.impossible, ours.stops)}.
These two rows come first because they depend on real distances and the clock, not on which
places or opening hours our data has. A long walk with too little time counts in both rows.

{table(ours, theirs)}

## How it was measured

- **Request:** the sample profile (`fixtures/sample.profile.json`), {START} to {END}, in
  Barcelona, Berlin, London, Hyderabad, New York, Paris, Rome and Tokyo. Each city has a budget
  in its own currency. The profile's fixed 8 active hours are left out for both.
- **Plain LLM:** `{models}` through Groq, temperature {temperatures}, asked on {when}. One
  answer per city. It was asked again only when a reply could not be read ({retried} of
  {len(records)} cities). Reasoning effort was medium, or low when a medium reply was refused
  ({low} of {len(records)} cities). Prompts and raw answers: `fixtures/compare/answers`. Earlier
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
  starts too soon to get there ({TIME_TOLERANCE} minutes of slack, low travel estimates).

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
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fetch", action="store_true", help="ask Groq for the missing answers")
    parser.add_argument("--refetch", action="store_true", help="ask again for every city")
    parser.add_argument("--review", action="store_true", help="list names still to check")
    args = parser.parse_args()
    if args.fetch or args.refetch:
        return fetch(refetch=args.refetch)

    missing = [c for c in CITIES if not (ANSWERS / f"{c}.json").exists()]
    if missing:
        print(f"No saved answer for: {', '.join(missing)}. Run with --fetch.", file=sys.stderr)
        return 1
    result = compare()
    if args.review or result["unreviewed"]:
        for city, name, local in result["unreviewed"]:
            print(f"{city} | {name} | {local or ''}")
        print(f"{len(result['unreviewed'])} name(s) to check in {NAME_MATCHES.name}.")
        # Never publish a table while a name is still undecided.
        return 0 if args.review else 1
    _write(OUTPUT, report(result))
    print(table(*totals(result["rows"])))
    for city, pair in result["rows"].items():
        for label, scored in zip(("Wanderwise", "LLM"), pair, strict=True):
            for detail in scored.details:
                print(f"  {city} | {label} | {detail}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
