"""Task #16: the checker that scores Wanderwise and the plain LLM (no network)."""

import json

import pytest

from optimizer import compare_llm as c

DAY = "2027-04-06"  # a Tuesday
PROFILE = {
    "day_start": "09:30",
    "day_end": "22:00",
    "max_walk_minutes": 20,
    "budget": {"total": 30, "currency": "EUR"},
}
WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def place(
    pid,
    lat=48.0,
    hours=("09:00", "18:00"),
    hours_confidence="known",
    cost=0,
    cost_confidence="known",
    name=None,
    popularity=0.5,
):
    return {
        "id": pid,
        "name": name or pid,
        "lat": lat,
        "lon": 2.0,
        "popularity": popularity,
        "hours": {**{d: [list(hours)] for d in WEEK}, "confidence": hours_confidence},
        "cost": {"amount": cost, "currency": "EUR", "confidence": cost_confidence},
    }


def stop(where, start, end, mode="none", day=DAY, found=c.MATCHED):
    name = where["id"] if where else "?"
    return c.Stop(day, name, c._minutes(start), c._minutes(end), mode, where, found)


def check(*stops, must_sees=()):
    return c.check(list(stops), PROFILE, list(must_sees))


def test_a_good_plan_has_no_problems():
    result = check(
        stop(place("a"), "10:00", "11:00"),
        stop(place("b", lat=48.005), "11:15", "12:00", "walk"),
        must_sees=["a", "z"],
    )

    assert (result.closed, result.long_walks, result.impossible, result.over_budget) == (0,) * 4
    assert (result.hours_known, result.walks) == (2, 1)
    assert (result.must_sees_planned, result.must_sees) == (1, 2)


@pytest.mark.parametrize(
    ("start", "end", "closed"),
    [
        ("10:00", "11:00", 0),
        ("17:30", "18:30", 1),  # still there after closing
        ("19:00", "20:00", 1),
    ],
)
def test_closed_needs_the_whole_visit_inside_the_hours(start, end, closed):
    assert check(stop(place("a"), start, end)).closed == closed


def test_closed_all_day():
    shut = place("a")
    shut["hours"]["tue"] = None

    assert check(stop(shut, "10:00", "11:00")).closed == 1


@pytest.mark.parametrize("confidence", ["inferred", "unknown"])
def test_hours_that_are_not_known_are_never_a_violation(confidence):
    result = check(stop(place("a", hours_confidence=confidence), "20:00", "21:00"))

    assert (result.closed, result.hours_known) == (0, 0)


def test_only_walked_legs_count_towards_the_walking_limit():
    far = place("b", lat=48.03)  # 3.3 km: about 58 minutes on foot
    walked = check(stop(place("a"), "10:00", "11:00"), stop(far, "12:30", "13:00", "walk"))
    ridden = check(stop(place("a"), "10:00", "11:00"), stop(far, "12:30", "13:00", "transit"))

    assert (walked.long_walks, walked.walks) == (1, 1)
    assert (ridden.long_walks, ridden.walks) == (0, 0)


def test_a_new_day_starts_without_a_leg():
    result = check(
        stop(place("a"), "10:00", "11:00"),
        stop(place("b", lat=48.5), "09:30", "10:00", "walk", day="2027-04-07"),
    )

    assert (result.walks, result.impossible) == (0, 0)


def test_only_known_prices_count_towards_the_budget():
    guess = stop(place("a", cost=500, cost_confidence="inferred"), "10:00", "11:00")
    known = stop(place("b", cost=31), "11:00", "12:00", "walk")

    assert check(guess).over_budget == 0
    assert (check(guess, known).over_budget, check(guess, known).prices_known) == (1, 1)


@pytest.mark.parametrize(
    ("second", "impossible"),
    [
        (("10:30", "11:30", "walk"), 1),  # overlaps
        (("11:00", "12:00", "walk"), 1),  # 19 minutes away, no time to walk
        (("11:15", "12:00", "walk"), 0),  # inside the 5 minutes of slack
        (("11:30", "11:15", "walk"), 1),  # ends before it starts
        (("21:30", "22:30", "walk"), 1),  # after the traveler's day
        (("25:10", "26:00", "walk"), 1),  # not a time
    ],
)
def test_impossible_times(second, impossible):
    result = check(stop(place("a"), "10:00", "11:00"), stop(place("b", lat=48.01), *second))

    assert result.impossible == impossible


def test_places_not_found_are_split_and_skip_the_map_checks():
    result = check(
        stop(None, "10:00", "11:00", found=c.REAL),
        stop(None, "11:00", "12:00", "walk", found=c.UNCONFIRMED),
    )

    assert (result.real_not_in_data, result.unconfirmed) == (1, 1)
    assert (result.hours_known, result.walks, result.prices_known) == (0, 0, 0)


def test_results_add_up_across_cities():
    one = check(stop(place("a"), "19:00", "20:00"), must_sees=["a"])
    ours, theirs = c.totals({"x": (one, one), "y": (one, one)})

    assert (ours.stops, ours.closed, ours.trips, ours.must_sees) == (2, 2, 2, 2)
    assert "| Closed at visit time (verified hours only) | 2 of 2 (100%) |" in c.table(ours, theirs)


# ---- names -----------------------------------------------------------------------------

PLACES = [
    place("cafe", name="Pantheon", popularity=0.1),
    place("temple", name="Pantheon"),
    place("tower", name="Tour Eiffel"),
]
DECISIONS = [
    {"city": "paris", "llm_name": "The Iron Lady", "match": "tower", "reason": "nickname"},
    {
        "city": "paris",
        "llm_name": "Real Cafe",
        "match": c.NO_MATCH,
        "exists": "real",
        "reason": "real",
    },
    {
        "city": "paris",
        "llm_name": "Made-up Cafe",
        "match": c.NO_MATCH,
        "exists": "unconfirmed",
        "reason": "nothing found",
    },
]


@pytest.mark.parametrize(
    ("name", "local", "expected"),
    [
        ("PANTHÉON", None, ("temple", c.MATCHED)),  # the most popular of two with one name
        ("Eiffel Tower", "Tour Eiffel", ("tower", c.MATCHED)),
        ("The Iron Lady", None, ("tower", c.MATCHED)),
        ("Real Cafe", None, (None, c.REAL)),
        ("Made-up Cafe", None, (None, c.UNCONFIRMED)),
        ("Eiffel Tower Summit", None, (None, c.UNREVIEWED)),  # similar is not the same
    ],
)
def test_names_match_exactly_or_by_hand(name, local, expected):
    found, how = c.NameMatcher("paris", PLACES, DECISIONS).find(name, local)

    assert (found and found["id"], how) == expected


def test_a_decision_only_counts_for_its_own_city():
    assert c.NameMatcher("rome", PLACES, DECISIONS).find("The Iron Lady") == (None, c.UNREVIEWED)


def test_saved_name_decisions_are_complete():
    for d in c.load_decisions():
        assert d["city"] in c.CITIES and d["llm_name"] and d["reason"]
        assert d["match"] != c.NO_MATCH or d["exists"] in (c.REAL, c.UNCONFIRMED, c.NOT_A_PLACE)


# ---- asking the model ------------------------------------------------------------------

GOOD = json.dumps(
    {
        "days": [
            {
                "date": day,
                "stops": [
                    {
                        "name": "A",
                        "start": "10:00",
                        "end": "11:00",
                        "travel_mode": "none",
                        "price": 5,
                    }
                ],
            }
            for day in ("2027-04-06", "2027-04-07", "2027-04-08")
        ]
    }
)


class Reply:
    def __init__(self, content, status=200):
        self.status_code = status
        self.text = content

    def json(self):
        return {"choices": [{"message": {"content": self.text}}]}


def fake_groq(*replies):
    left = list(replies)
    return lambda url, *, json, headers, timeout: left.pop(0)


def test_the_saved_record_has_the_request_but_never_the_key():
    record = c.ask("paris", "secret-key", post=fake_groq(Reply(GOOD)))

    assert record["model"] == "openai/gpt-oss-20b"
    assert record["temperature"] == 0
    assert record["prompt"] == c.prompt_for("paris")
    assert c.answer_of(record) == json.loads(GOOD)
    assert "secret-key" not in json.dumps(record)


def test_an_unreadable_reply_is_asked_again_and_kept():
    record = c.ask("paris", "k", post=fake_groq(Reply('{"days": []}'), Reply(GOOD)))

    assert [bool(a["problems"]) for a in record["attempts"]] == [True, False]
    assert record["used_attempt"] == 2
    assert "could not be read" in record["attempts"][1]["added_to_prompt"]


def test_a_rate_limit_waits_and_is_not_an_attempt():
    waits = []
    groq = fake_groq(Reply("slow down", 429), Reply(GOOD))
    record = c.ask("paris", "k", post=groq, sleep=waits.append)

    assert len(waits) == 1 and len(record["attempts"]) == 1


def test_a_plan_missing_a_day_is_not_readable():
    short = json.dumps({"days": json.loads(GOOD)["days"][:2]})

    assert c.answer_problems(GOOD) == []
    assert c.answer_problems(short)


def test_without_a_key_nothing_is_asked(monkeypatch, capsys):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    assert c.fetch() == 1
    assert "GROQ_API_KEY is not set" in capsys.readouterr().err


def test_the_prompt_holds_the_whole_request():
    text = c.prompt_for("tokyo")[1]["content"]

    for part in ("Tokyo", "Tuesday 2027-04-06", "09:30", "22:00", "200000 JPY", "20 minutes"):
        assert part in text


def test_failed_replies_are_saved_with_the_reason(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GROQ_API_KEY", "secret-key")
    monkeypatch.setattr(c, "ROOT", tmp_path)
    monkeypatch.setattr(c, "ANSWERS", tmp_path / "answers")
    monkeypatch.setattr(c, "FAILED", tmp_path / "failed")
    monkeypatch.setattr(c, "CITIES", {"paris": c.CITIES["paris"]})
    refusal = Reply('{"error": {"message": "bad JSON", "failed_generation": "{"}}', 400)
    asked = c.ask

    def unreadable(city, key):
        monkeypatch.setattr(c, "prompt_for", lambda _: [{"role": "user", "content": "plan"}])
        return asked(city, key, post=fake_groq(refusal, Reply("{}"), refusal))

    monkeypatch.setattr(c, "ask", unreadable)

    assert c.fetch() == 1
    saved = (tmp_path / "failed" / "paris.json").read_text(encoding="utf-8")
    assert "failed_generation" in saved and "'days' is a required property" in saved
    assert "secret-key" not in saved + capsys.readouterr().err


@pytest.mark.parametrize(("text", "mode"), [
    (None, "none"), ("none", "none"), ("Walking", "walk"), ("metro", "transit"), ("Taxi", "taxi"),
])
def test_travel_modes_are_read_leniently(text, mode):
    assert c._mode(text) == mode


def test_a_refused_reply_is_asked_again_with_less_reasoning():
    bodies = []
    groq = fake_groq(Reply('{"error": {"message": "Failed to validate JSON"}}', 400), Reply(GOOD))

    def post(url, *, json, headers, timeout):
        bodies.append(json)
        return groq(url, json=json, headers=headers, timeout=timeout)

    record = c.ask("paris", "k", post=post)

    assert [b["reasoning_effort"] for b in bodies] == ["medium", "low"]
    assert all(b["max_completion_tokens"] == 6000 for b in bodies)
    assert record["reasoning_effort"] == "low"


def test_harmless_wrapping_around_a_plan_is_read():
    plan = json.loads(GOOD)
    gaps = {"days": [plan["days"][0], "", *plan["days"][1:], ""]}

    assert c.answer_problems(json.dumps([plan])) == []
    assert c.read_answer(json.dumps(gaps)) == plan


def test_a_must_see_counts_when_it_is_visited_under_another_record():
    museum = stop(place("museum"), "10:00", "11:00")
    museum.also = "palace"

    assert check(museum, must_sees=["palace"]).must_sees_planned == 1


def test_saved_answers_use_the_first_readable_reply():
    for path in c.ANSWERS.glob("*.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        readable = [not c.answer_problems(a["raw"]) for a in record["attempts"]]
        assert record["used_attempt"] == readable.index(True) + 1, path.name
        assert record["prompt"] == c.prompt_for(record["city"]), path.name


def test_seeing_a_closed_place_from_the_street_is_not_a_closed_visit():
    tower = stop(place("a"), "20:00", "21:00")
    tower.outside = True

    assert (check(tower).closed, check(tower).hours_known) == (0, 0)


def test_going_back_to_the_hotel_is_not_a_stop():
    answer = {"days": [{"date": DAY, "stops": [
        {"name": "Pantheon", "start": "10:00", "end": "11:00"},
        {"name": "Return to Hotel", "start": "21:00", "end": "22:00"},
    ]}]}
    hotel = {
        "city": "paris",
        "llm_name": "Return to Hotel",
        "match": c.NO_MATCH,
        "exists": c.NOT_A_PLACE,
        "reason": "not a visit",
    }

    stops = c.llm_stops(answer, c.NameMatcher("paris", PLACES, [hotel]))

    assert [s.name for s in stops] == ["Pantheon"]
