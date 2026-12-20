"""FastAPI service — the orchestrator.

Endpoints:
    POST /plan                      profile + destination + dates -> Itinerary (saved as a trip)
    GET  /trips/{trip_id}           the trip's current Itinerary
    POST /trips/{trip_id}/feedback  record accepted/rejected places, re-plan, return the Itinerary
    POST /trips/{trip_id}/chat      "day 2 is too tiring" -> one checked change, re-planned
    POST /trips/{trip_id}/undo      back to the version before the last chat change
    DELETE /trips/{trip_id}/days/{day}/limit  stop keeping a lightened day light
    GET  /trips/{trip_id}/suggestions  up to 5 places to swap in for a stop or add to a day
    POST /profile/from-text         free-text trip description -> TravelerProfile (via /ai)

Every incoming profile and every outgoing itinerary is validated against the contracts,
so the moment any component drifts from the agreed shapes, we find out here.

Planning goes through `optimizer.scheduler.plan_itinerary`, which respects opening
hours, travel time, budget and walking limits. `api/scheduler_stub.py` is kept as the
original baseline.
"""

from __future__ import annotations

import logging
import uuid
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ai import LLM, LLMError, LLMUnavailable, ProfileExtractionError, extract_profile, get_llm
from ai.trip_tools import BadToolCall, choose_tool, read_call
from api import trip_chat
from api.contracts import load_categories, validate
from api.trips import open_store
from ingest.catalog import CityFetchFailed, CityNotAvailable
from optimizer.scheduler import plan_itinerary
from optimizer.suggest import suggest_for_trip

app = FastAPI(
    title="Wanderwise Travel Planning API",
    description=(
        "Personalized travel recommendations with "
        "constraint-aware itinerary optimization."
    ),
    version="1.0.0",
)

# Allow frontend communication during development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(LLMUnavailable)
def llm_unavailable(_request: Request, exc: LLMUnavailable) -> JSONResponse:
    """503 when there is no usable model. get_llm raises this before an endpoint starts (no
    GROQ_API_KEY, say), where the endpoint's own try/except can't catch it."""
    return JSONResponse(status_code=503, content={"detail": str(exc)})


_DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "wanderwise.db"
# Postgres when DATABASE_URL is set (trips survive redeploys), else SQLite on disk.
store = open_store(_DEFAULT_DB)
chat_limit = trip_chat.ChatLimits()
log = logging.getLogger(__name__)


class PlanRequest(BaseModel):
    profile: dict[str, Any]
    destination: dict[str, Any]
    start_date: str
    end_date: str


class Feedback(BaseModel):
    accepted: list[str] = []
    rejected: list[str] = []
    # The day an added place is for (YYYY-MM-DD). With it, only that day is re-planned;
    # without it, an add or an undo re-plans the whole trip.
    date: str | None = None


class ProfileText(BaseModel):
    text: str


class ChatMessage(BaseModel):
    message: str
    # What the traveler wrote before the assistant asked a question; `message` answers it.
    earlier: str = ""


class UndoRequest(BaseModel):
    change_id: str


MAX_PROFILE_TEXT = 2000  # characters; a trip description, not an essay


def _request_errors(req: PlanRequest) -> list[str]:
    """Checks the schemas can't express: real dates in order, and a non-empty daily window."""
    errors: list[str] = []
    try:
        start, end = date.fromisoformat(req.start_date), date.fromisoformat(req.end_date)
    except ValueError:
        errors.append("start_date and end_date must be dates in YYYY-MM-DD format.")
    else:
        if end < start:
            errors.append("end_date can't be before start_date.")
    # The profile schema guarantees zero-padded HH:MM, so string comparison is safe here.
    if req.profile["day_end"] <= req.profile["day_start"]:
        errors.append("profile.day_end must be later than profile.day_start.")
    return errors


def _city_errors(exc: Exception) -> HTTPException:
    if isinstance(exc, CityFetchFailed):
        # The city may be fine; OpenStreetMap is down or rate limiting us. Worth a retry.
        return HTTPException(status_code=503, detail={"destination_errors": [str(exc)]})
    # Say so plainly instead of planning a trip in some other city.
    return HTTPException(status_code=422, detail={"destination_errors": [str(exc)]})


def _is_iso_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _build_itinerary(
    request: dict[str, Any],
    trip_id: str | None = None,
    must_visit_on: dict[str, str] | None = None,
    keep_days: dict[str, list[dict[str, Any]]] | None = None,
    dinners: list[str] | None = None,
) -> dict[str, Any]:
    """`dinners`: restaurants that stay in the evening this time (see trip_chat.dinners_on);
    the ones the traveler asked for as dinner are in the request and always do."""
    try:
        itinerary = plan_itinerary(
            request["profile"],
            request["destination"],
            request["start_date"],
            request["end_date"],
            trip_id=trip_id,
            must_visit_on=must_visit_on,
            keep_days=keep_days,
            day_limits=request.get("day_limits"),
            evening=[*request.get("dinners", []), *(dinners or [])],
        )
    except CityNotAvailable as exc:  # CityFetchFailed is a CityNotAvailable too
        raise _city_errors(exc) from exc
    # If our own output breaks the contract, fail loudly — that's a bug, not a bad request.
    itinerary_errors = validate("itinerary", itinerary)
    if itinerary_errors:
        raise HTTPException(status_code=500, detail={"itinerary_errors": itinerary_errors})
    return itinerary


def _load_trip(trip_id: str) -> dict[str, Any]:
    trip = store.get(trip_id)
    if trip is None:
        raise HTTPException(status_code=404, detail=f"No trip with id {trip_id!r}.")
    return trip


def _merge_feedback(current: dict[str, list[str]], new: Feedback) -> dict[str, list[str]]:
    """Add the new decisions to the profile's feedback. The newest decision on a place wins."""
    accepted = [p for p in current.get("accepted", []) if p not in new.rejected]
    rejected = [p for p in current.get("rejected", []) if p not in new.accepted]
    accepted += [p for p in new.accepted if p not in accepted]
    rejected += [p for p in new.rejected if p not in rejected]
    return {"accepted": accepted, "rejected": rejected}


def _swap_days(itinerary: dict[str, Any], feedback: Feedback) -> dict[str, str]:
    """On a swap (a stop rejected and a place accepted together), the new place should go
    on the day of the stop it replaces: {accepted_place_id: that day}."""
    if not (feedback.accepted and feedback.rejected):
        return {}
    swapped_out = feedback.rejected[0]
    day = next(
        (d["date"] for d in itinerary.get("days", [])
         if any(i["place_id"] == swapped_out for i in d["items"])),
        None,
    )
    return {pid: day for pid in feedback.accepted} if day else {}


def _days_to_replan(itinerary: dict[str, Any], feedback: Feedback) -> set[str] | None:
    """The days this feedback changes, or None to re-plan the whole trip.

    A removed or swapped-out stop changes its own day; an add changes the day it names.
    Every other day stays exactly as the traveler saw it. An add or an undo without a day
    gives no day to aim at, so the whole trip is re-planned as before.
    """
    day_of = {
        item["place_id"]: day["date"]
        for day in itinerary.get("days", []) for item in day["items"]
    }
    days = {day_of[pid] for pid in feedback.rejected if pid in day_of}
    if feedback.date:
        days.add(feedback.date)
    elif feedback.accepted and not days:
        return None
    return days or None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/plan")
def plan(req: PlanRequest) -> dict[str, Any]:

    # Step 1: Validate traveler profile
    profile_errors = validate(
        "traveler-profile",
        req.profile
    )

    if profile_errors:
        raise HTTPException(
            status_code=422,
            detail={
                "profile_errors": profile_errors
            }
        )

    request_errors = _request_errors(req)
    if request_errors:
        raise HTTPException(status_code=422, detail={"request_errors": request_errors})

    request = req.model_dump()
    itinerary = _build_itinerary(request)
    store.save(itinerary["trip_id"], request, itinerary)
    return itinerary


@app.get("/trips/{trip_id}")
def get_trip(trip_id: str) -> dict[str, Any]:
    return _load_trip(trip_id)["itinerary"]


@app.post("/trips/{trip_id}/feedback")
def give_feedback(trip_id: str, feedback: Feedback) -> dict[str, Any]:
    """Record accepted/rejected places on the trip's profile, then re-plan the trip.

    Rejected places are left out of the new plan. Accepted places (a swap, an added place,
    an undone removal) are must-visit: the optimizer schedules each one where it fits, and
    on a swap, on the day of the stop it replaces when there is room. One that fits nowhere
    is named in the itinerary's warnings.

    Only the days the feedback touches are re-planned: the day of a removed or swapped
    stop, or the `date` an added place is for. The other days stay exactly as they were.
    """
    both = set(feedback.accepted) & set(feedback.rejected)
    if both:
        raise HTTPException(
            status_code=422,
            detail=f"A place can't be both accepted and rejected: {sorted(both)}",
        )
    if feedback.date is not None and not _is_iso_date(feedback.date):
        raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD.")

    request, itinerary = _replan(_load_trip(trip_id), feedback)
    store.save(trip_id, request, itinerary)
    return itinerary


def _replan(trip: dict[str, Any], feedback: Feedback) -> tuple[dict[str, Any], dict[str, Any]]:
    """(request, itinerary) after the feedback. Nothing is saved, and `trip` is left as it was."""
    request = deepcopy(trip["request"])
    profile = request["profile"]
    profile["feedback"] = _merge_feedback(profile.get("feedback", {}), feedback)

    previous = trip["itinerary"]
    # Adding a place to a day kept light makes room for it, rather than pushing a stop out.
    if feedback.date in request.get("day_limits", {}):
        request["day_limits"][feedback.date] += len(feedback.accepted)
    must_visit_on = _swap_days(previous, feedback)
    if feedback.date:
        must_visit_on.update({pid: feedback.date for pid in feedback.accepted})
    replan = _days_to_replan(previous, feedback)
    keep_days = (
        {d["date"]: d["items"] for d in previous["days"] if d["date"] not in replan}
        if replan is not None else None
    )
    # On a re-planned day, the stops the traveler did not remove stay on it; only the gap
    # is filled (and the order may change to fit the new stop).
    for day in previous["days"] if replan is not None else []:
        if day["date"] in replan:
            for item in day["items"]:
                if item["place_id"] not in feedback.rejected:
                    must_visit_on.setdefault(item["place_id"], day["date"])
    itinerary = _build_itinerary(
        request,
        trip_id=previous["trip_id"],
        must_visit_on=must_visit_on,
        keep_days=keep_days,
        dinners=trip_chat.dinners_on(previous, replan or set()),
    )
    return request, itinerary


def _replan_with(
    trip: dict[str, Any], place_id: str, day: str, *, dinner: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(request, itinerary) with a place added to a day, and kept for the evening if it is
    dinner, also when the trip is re-planned later. Nothing is saved."""
    request = {**trip["request"]}
    if dinner:
        request["dinners"] = [*request.get("dinners", []), place_id]
    return _replan({**trip, "request": request}, Feedback(accepted=[place_id], date=day))


def _replan_all(request: dict[str, Any], trip_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    return request, _build_itinerary(request, trip_id=trip_id)


def _replan_day(
    trip: dict[str, Any], day: str, *, limit: int | None, stops: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(request, itinerary) with one day re-planned around `stops`, with at most `limit` stops
    on it (None: no limit). Every other day stays exactly as it was. Nothing is saved."""
    request = deepcopy(trip["request"])
    limits = request.setdefault("day_limits", {})
    if limit is None:
        limits.pop(day, None)
    else:
        limits[day] = limit
    previous = trip["itinerary"]
    itinerary = _build_itinerary(
        request,
        trip_id=previous["trip_id"],
        must_visit_on={pid: day for pid in stops},
        keep_days={d["date"]: d["items"] for d in previous["days"] if d["date"] != day},
        dinners=trip_chat.dinners_on(previous, {day}),
    )
    return request, itinerary


@app.delete("/trips/{trip_id}/days/{day}/limit")
def clear_day_limit(trip_id: str, day: str) -> dict[str, Any]:
    """Stop keeping a day light: its stops stay, and the free time may be filled again."""
    trip = _load_trip(trip_id)
    if day not in trip["request"].get("day_limits", {}):
        raise HTTPException(status_code=404, detail="That day has no stop limit.")
    items = next(d["items"] for d in trip["itinerary"]["days"] if d["date"] == day)
    request, itinerary = _replan_day(
        trip, day, limit=None, stops=[item["place_id"] for item in items]
    )
    store.save(trip_id, request, itinerary)
    return itinerary


@app.post("/trips/{trip_id}/chat")
def chat(
    trip_id: str, body: ChatMessage, llm: Annotated[LLM, Depends(get_llm)], http: Request
) -> dict[str, Any]:
    """Change the trip from a message such as "day 2 is too tiring".

    The model only picks a tool; the planner makes the change. Returns {"status": "changed",
    "message", "itinerary", "profile", "change_id"} or, when nothing changed, {"status":
    "unchanged" or "question", "message"}. The message is written here, never by the model.
    The answer to a question comes with the traveler's first message as `earlier`.
    """
    text, earlier = body.message.strip(), body.earlier.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Write what you'd like to change.")
    if max(len(text), len(earlier)) > trip_chat.MAX_MESSAGE:
        raise HTTPException(
            status_code=422, detail=f"Please keep it under {trip_chat.MAX_MESSAGE} characters."
        )
    trip = _load_trip(trip_id)
    too_many = chat_limit.check(trip_id, trip_chat.client_ip(http))
    if too_many:
        raise HTTPException(status_code=429, detail=too_many)
    categories = list(load_categories()["categories"])
    try:
        trip_chat.city_of(trip["request"])  # loads the English names of its stops
    except CityNotAvailable as exc:
        raise _city_errors(exc) from exc
    try:
        calls = choose_tool(text, earlier, trip, categories, llm)
    except LLMUnavailable:
        raise  # 503, see llm_unavailable
    except LLMError as exc:
        log.warning("Trip chat: the model failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="The trip assistant couldn't answer just now. Nothing changed.",
        ) from exc

    if len(calls) > 1:
        return {"status": "unchanged", "message": trip_chat.ONE_AT_A_TIME}
    # The trip may have changed while the model was thinking: check and change the latest one.
    trip = _load_trip(trip_id)
    try:
        if not calls:
            raise BadToolCall("No tool chosen.")
        name, arguments = read_call(calls[0], trip["itinerary"], categories)
    except BadToolCall as exc:
        log.info("Trip chat: %s", exc)
        return {"status": "unchanged", "message": trip_chat.NOT_UNDERSTOOD}

    said = f"{earlier} {text}"
    setting = None
    try:
        if name == "cannot_do":
            raise trip_chat.Refused(trip_chat.CANNOT_DO)
        if name == "several_changes":
            raise trip_chat.Refused(trip_chat.ONE_AT_A_TIME)
        if name == "ask":
            raise trip_chat.Question(trip_chat.question(arguments["topic"], trip["itinerary"]))
        if name == "lighten_day":
            request, after = trip_chat.lighten(trip, arguments["date"], _replan_day)
        elif name == "remove_stop":
            request, after = _replan(trip, Feedback(rejected=[arguments["place_id"]]))
        elif name == "add_place":
            request, after = trip_chat.add_place(
                trip,
                arguments["date"],
                arguments.get("kind"),
                arguments.get("name"),
                said,
                _replan_with,
            )
        else:
            (request, after), setting = trip_chat.change_setting(
                trip,
                arguments["name"],
                arguments["value"],
                said,
                lambda changed: _replan_all(changed, trip_id),
            )
    except trip_chat.Question as exc:
        return {"status": "question", "message": str(exc)}
    except trip_chat.Refused as exc:
        return {"status": "unchanged", "message": str(exc)}
    except CityNotAvailable as exc:
        raise _city_errors(exc) from exc

    message = trip_chat.summary(trip["itinerary"], after)
    if setting:
        message = f"{setting} {message or 'Your stops stay the same.'}"
    if message is None:
        return {"status": "unchanged", "message": "That wouldn't change anything in this trip."}
    change_id = str(uuid.uuid4())
    store.save(trip_id, request, after, undo={"change_id": change_id, **trip})
    return {
        "status": "changed",
        "message": message,
        "itinerary": after,
        "profile": request["profile"],
        "change_id": change_id,
    }


@app.post("/trips/{trip_id}/undo")
def undo(trip_id: str, body: UndoRequest) -> dict[str, Any]:
    """Put back the exact version before the last chat change (not a re-plan)."""
    _load_trip(trip_id)
    previous = store.get_undo(trip_id)
    if previous is None or previous["change_id"] != body.change_id:
        raise HTTPException(
            status_code=409,
            detail="The trip has changed since then, so this can't be undone any more.",
        )
    store.save(trip_id, previous["request"], previous["itinerary"])
    return {"itinerary": previous["itinerary"], "profile": previous["request"]["profile"]}


@app.get("/trips/{trip_id}/suggestions")
def suggestions(
    trip_id: str,
    replace: Annotated[str | None, Query(description="place_id of the stop to swap out")] = None,
    date: Annotated[str | None, Query(description="YYYY-MM-DD day to add a place to")] = None,
) -> dict[str, Any]:
    """Up to 5 places, best first, to swap in for `replace` or add to `date`.

    Ranked like planning (rule score, the trained ranker when a model exists, verified
    hours preferred), then by fit for the moment: open that day, near the replaced stop or
    the day's stops, indoors when rain is likely. Places already in the trip or rejected
    are left out. Choosing one goes through POST /trips/{id}/feedback as usual.
    """
    trip = _load_trip(trip_id)
    if date is not None and not _is_iso_date(date):
        raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD.")
    try:
        found = suggest_for_trip(trip["request"], trip["itinerary"], replace=replace, day=date)
    except CityNotAvailable as exc:
        raise _city_errors(exc) from exc
    return {"suggestions": found}


@app.post("/profile/from-text")
def profile_from_text(body: ProfileText, llm: Annotated[LLM, Depends(get_llm)]) -> dict[str, Any]:
    """Turn a free-text trip description into a TravelerProfile the form can start from.

    Returns {"profile": TravelerProfile, "defaults_used": [field, ...]}. `defaults_used`
    names the fields the traveler didn't mention, which were filled with the form's
    starting values, so the UI can ask the traveler to check them.
    """
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="text must not be empty.")
    if len(text) > MAX_PROFILE_TEXT:
        raise HTTPException(
            status_code=422, detail=f"text must be at most {MAX_PROFILE_TEXT} characters."
        )
    try:
        result = extract_profile(text, llm)
    except LLMUnavailable:
        raise  # 503, see llm_unavailable
    except (LLMError, ProfileExtractionError) as exc:
        # The model answered, but not with a usable profile. Not the client's fault.
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"profile": result.profile, "defaults_used": result.defaults_used}
