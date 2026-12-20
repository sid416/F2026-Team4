"""How many chat messages are allowed: fake time, no model, no network."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from ai import get_llm
from ai.tests.fakes import FakeToolLLM
from api import main
from api.main import app
from api.tests.test_trip_chat import ROOT, plan, saved
from api.trip_chat import ChatLimits, client_ip

HOUR = 3600


@pytest.fixture
def now():
    return [0.0]


@pytest.fixture
def limits(now):
    return ChatLimits(clock=lambda: now[0])


def spread(limits, now, count, trip="t", ip="1.1.1.1"):
    """Send `count` messages 20 seconds apart, so the minute limit is never reached."""
    replies = []
    for _ in range(count):
        replies.append(limits.check(trip, ip))
        now[0] += 20
    return replies


def test_twenty_an_hour_per_trip(limits, now):
    for n in range(20):  # a new visitor each time
        assert limits.check("t", f"1.1.1.{n}") is None
        now[0] += 20
    assert "20 chat messages an hour for this trip" in limits.check("t", "2.2.2.2")
    assert limits.check("other", "2.2.2.2") is None


def test_twenty_an_hour_per_ip_over_many_trips(limits):
    for n in range(20):
        assert limits.check(f"t{n}", "1.1.1.1") is None
    assert "20 chat messages an hour from your connection" in limits.check("new", "1.1.1.1")
    assert limits.check("new", "2.2.2.2") is None


def test_the_message_says_how_long_to_wait(limits, now):
    spread(limits, now, 20)  # the first at 0 s; it is now 400 s
    assert limits.check("t", "1.1.1.1") == (
        "You've reached the limit of 20 chat messages an hour for this trip. You can write "
        "again in about 54 minutes. Nothing changed, and the buttons on each stop still work."
    )
    now[0] = HOUR - 5
    assert "in about 1 minute." in limits.check("t", "1.1.1.1")
    now[0] = HOUR
    assert limits.check("t", "1.1.1.1") is None


def test_a_blocked_message_uses_up_nothing(limits, now):
    spread(limits, now, 20, trip="full")  # the address 1.1.1.1 is full too
    for _ in range(30):
        assert limits.check("fresh", "1.1.1.1")
    assert spread(limits, now, 20, trip="fresh", ip="2.2.2.2") == [None] * 20


def request_from(host, headers):
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw, "client": (host, 1234)})


@pytest.mark.parametrize(
    ("render", "header", "host", "expected"),
    [
        ("true", "203.0.113.7", "10.0.0.1", "203.0.113.7"),
        ("true", "2001:db8:1:2:3:4:5:6", "10.0.0.1", "2001:db8:1:2::/64"),
        ("true", "::ffff:203.0.113.7", "10.0.0.1", "203.0.113.7"),  # IPv4 written as IPv6
        ("true", "not an address", "10.0.0.1", "10.0.0.1"),
        ("true", None, "10.0.0.1", "10.0.0.1"),
        (None, "203.0.113.7", "198.51.100.4", "198.51.100.4"),  # faked: no Cloudflare in front
        (None, None, "testclient", "testclient"),
    ],
)
def test_client_ip(monkeypatch, render, header, host, expected):
    monkeypatch.delenv("RENDER", raising=False)
    if render:
        monkeypatch.setenv("RENDER", render)
    headers = {"X-Forwarded-For": "9.9.9.9"}  # never used
    if header:
        headers["CF-Connecting-IP"] = header
    assert client_ip(request_from(host, headers)) == expected


@pytest.fixture
def send(monkeypatch, now):
    """send(trip, **headers): one chat message, with a model that never picks a tool."""
    monkeypatch.setattr(main, "chat_limit", ChatLimits(clock=lambda: now[0]))
    client = TestClient(app)

    def post(trip, **headers):
        post.llm = FakeToolLLM([])
        app.dependency_overrides[get_llm] = lambda: post.llm
        return client.post(
            f"/trips/{trip['trip_id']}/chat", json={"message": "hello"}, headers=headers
        )

    yield post
    app.dependency_overrides.pop(get_llm, None)


@pytest.mark.parametrize("cloudflare", [{"CF-Connecting-IP": "203.0.113.7"}, {}])
def test_a_faked_x_forwarded_for_does_not_get_around_the_limit(monkeypatch, send, cloudflare):
    monkeypatch.setenv("RENDER", "true")
    trips = [plan() for _ in range(5)]  # four messages each: no trip or minute limit is reached
    for n in range(20):
        faked = {"X-Forwarded-For": f"198.51.100.{n}"}
        assert send(trips[n % 5], **faked, **cloudflare).status_code == 200
    resp = send(plan(), **{"X-Forwarded-For": "198.51.100.99"}, **cloudflare)
    assert resp.status_code == 429
    assert "from your connection" in resp.json()["detail"]


def test_two_visitors_behind_renders_proxy_have_separate_limits(monkeypatch, send):
    """On Render every request comes from the proxy's address. The visitor's own address is
    in CF-Connecting-IP, so one busy visitor must not block the next one."""
    monkeypatch.setenv("RENDER", "true")
    proxy = TestClient(app, client=("10.0.0.1", 50000))

    def visit(visitor, trip):
        send.llm = FakeToolLLM([])
        app.dependency_overrides[get_llm] = lambda: send.llm
        return proxy.post(
            f"/trips/{trip['trip_id']}/chat",
            json={"message": "hello"},
            headers={"CF-Connecting-IP": visitor, "X-Forwarded-For": f"{visitor}, 10.0.0.1"},
        )

    for visitor in ("203.0.113.7", "198.51.100.4"):
        trips = [plan() for _ in range(5)]  # four messages each: no limit per trip is reached
        for n in range(20):
            assert visit(visitor, trips[n % 5]).status_code == 200
        blocked = visit(visitor, plan())
        assert blocked.status_code == 429
        assert "from your connection" in blocked.json()["detail"]


def test_the_endpoint_answers_429_and_does_not_ask_the_model(send, now):
    trip = plan()
    for _ in range(20):
        assert send(trip).status_code == 200
        now[0] += 20
    resp = send(trip)
    assert resp.status_code == 429
    assert "20 chat messages an hour" in resp.json()["detail"]
    assert send.llm.calls == []
    assert saved(trip) == trip


def test_messages_that_never_reach_the_model_are_not_counted(send):
    trip = plan()
    for _ in range(30):
        assert send({"trip_id": "nope"}).status_code == 404
    assert send(trip).status_code == 200


def test_the_deployed_server_does_not_take_the_address_from_x_forwarded_for():
    """By default uvicorn puts X-Forwarded-For into request.client for senders it trusts,
    before our code runs (TestClient skips uvicorn)."""
    blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
    [start] = [line for line in blueprint.splitlines() if "uvicorn api.main:app" in line]
    assert "--no-proxy-headers" in start
