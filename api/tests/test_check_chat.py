"""The real-Groq check itself, tested with a fake model: no network, no key, no waiting."""

from __future__ import annotations

import json

import pytest

from ai import LLMError, LLMUnavailable, ToolCall
from ai.tests.fakes import FakeToolLLM, call
from api import check_chat, main
from api.check_chat import Case, RecordingLLM, render, run

DAY_2 = "2027-04-07"
LIGHTER = Case("day 2 is too tiring", ("lighten_day",))


def test_each_message_is_run_on_its_own_trip():
    results = run(FakeToolLLM(call("lighten_day", date=DAY_2), call("lighten_day", date=DAY_2)),
                  [LIGHTER, LIGHTER])
    first, second = results
    assert first["status"] == second["status"] == "changed"
    assert first["reply"] == second["reply"]  # the second did not start from the lighter trip
    assert first["calls"] == [{"tool": "lighten_day", "arguments": {"date": DAY_2}}]
    assert first["as_expected"] is True


def test_the_apps_own_store_and_limits_are_put_back():
    store, limit = main.store, main.chat_limit
    results = run(FakeToolLLM(*[call("cannot_do")] * 25), [Case("hi", ("cannot_do",))] * 25)
    assert {r["status"] for r in results} == {"unchanged"}  # never "too many messages"
    assert main.store is store and main.chat_limit is limit


def test_an_unexpected_tool_is_marked():
    (result,) = run(FakeToolLLM(call("cannot_do")), [LIGHTER])
    assert result["as_expected"] is False


def test_two_calls_are_right_only_where_two_were_asked():
    both = [*call("lighten_day", date=DAY_2), *call("cannot_do")]
    two, one = run(FakeToolLLM(both, both), [Case("a and b", ("two calls",)), LIGHTER])
    assert two["as_expected"] is True and "One change at a time" in two["reply"]
    assert one["as_expected"] is False


def test_saying_there_are_several_changes_is_right_too():
    case = next(c for c in check_chat.MESSAGES if " and add " in c.message)
    (result,) = run(FakeToolLLM(call("several_changes")), [case])
    assert result["as_expected"] is True


def test_arguments_that_are_not_json_are_kept_as_text():
    (result,) = run(FakeToolLLM([ToolCall("lighten_day", "{oops")]), [LIGHTER])
    assert result["calls"] == [{"tool": "lighten_day", "arguments": "{oops"}]


class Scripted:
    """Raises the given errors first, then answers."""

    def __init__(self, *errors):
        self.errors = list(errors)

    def choose_tools(self, messages, tools):
        if self.errors:
            raise self.errors.pop(0)
        return call("cannot_do")


BUSY = "Groq returned HTTP 429: slow down"


def test_it_waits_and_tries_again_when_groq_is_busy():
    slept = []
    llm = RecordingLLM(Scripted(LLMError(BUSY)), sleep=slept.append)
    assert llm.choose_tools([], []) == call("cannot_do")
    assert slept == [65]


def test_it_gives_up_after_five_waits():
    slept = []
    llm = RecordingLLM(Scripted(*[LLMError(BUSY)] * 9), sleep=slept.append)
    with pytest.raises(LLMError):
        llm.choose_tools([], [])
    assert len(slept) == 5


def test_a_model_error_is_one_failed_message_not_the_end():
    results = run(Scripted(LLMError("Groq returned HTTP 500: oops")), [LIGHTER, LIGHTER])
    assert results[0]["status"] == "error 502"
    assert results[0]["error"] == "Groq returned HTTP 500: oops"
    assert results[0]["as_expected"] is False
    assert results[1]["status"] == "unchanged"


def test_the_report_shows_every_message_and_its_reply():
    results = run(FakeToolLLM(call("lighten_day", date=DAY_2), call("cannot_do")),
                  [LIGHTER, Case("a | b", ("lighten_day",))])
    text = render(results, "some/model", "2026-12-20")
    assert "some/model" in text and "2026-12-20" in text
    assert "1 of 2" in text
    assert "day 2 is too tiring" in text and results[0]["reply"] in text
    assert "a \\| b" in text  # does not break the table


def test_the_messages_to_check():
    assert 15 <= len(check_chat.MESSAGES) <= 17
    said = [case.message for case in check_chat.MESSAGES]
    for message in ("day 2 is too tiring", "add the Vatican", "remove the museum",
                    "make it cheaper"):
        assert message in said


@pytest.fixture
def docs(tmp_path, monkeypatch):
    monkeypatch.setattr(check_chat, "DOCS", tmp_path)
    (tmp_path / "chat-check.md").write_text("the old report")
    return tmp_path


def test_without_a_key_nothing_is_written(docs, monkeypatch, capsys):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert check_chat.main() == 1
    assert "GROQ_API_KEY" in capsys.readouterr().out
    assert (docs / "chat-check.md").read_text() == "the old report"


def test_a_refused_key_stops_the_check_and_keeps_the_old_report(docs, monkeypatch, capsys):
    refused = LLMUnavailable("Groq rejected the API key. Check GROQ_API_KEY.")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    monkeypatch.setattr(check_chat, "GroqLLM", lambda **_: Scripted(*[refused] * 99))
    assert check_chat.main() == 1
    assert "rejected the API key" in capsys.readouterr().out
    assert (docs / "chat-check.md").read_text() == "the old report"


def test_the_key_is_never_shown_or_saved(docs, monkeypatch, capsys):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    monkeypatch.setattr(check_chat, "MESSAGES", [LIGHTER])
    monkeypatch.setattr(check_chat, "GroqLLM", lambda **_: Scripted())
    assert check_chat.main() == 0
    saved = (docs / "chat-check.md").read_text("utf-8") + (docs / "chat-check.json").read_text()
    assert "gsk_secret" not in saved + capsys.readouterr().out
    assert json.loads((docs / "chat-check.json").read_text("utf-8"))["results"]


def test_the_groq_account_id_is_left_out():
    error = LLMError("Groq returned HTTP 500: in organization `org_01abcXYZ` on tokens")
    (result,) = run(Scripted(error), [LIGHTER])
    assert "org_01abcXYZ" not in json.dumps(result)
    assert "organization" in result["error"]
