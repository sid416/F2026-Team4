"""Tests for the Ollama provider and provider selection, with a fake HTTP layer."""

from __future__ import annotations

import pytest
import requests

from ai.llm import GroqLLM, LLMError, LLMUnavailable, OllamaLLM, ToolCall, get_llm


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


def _ok(content='{"a": 1}'):
    return FakeResponse(payload={"message": {"role": "assistant", "content": content}})


def test_sends_a_chat_request_with_the_schema():
    sent = {}

    def post(url, *, json, timeout):
        sent.update(url=url, body=json, timeout=timeout)
        return _ok()

    llm = OllamaLLM("llama3", "http://ollama:11434/", post=post)
    out = llm.chat([{"role": "user", "content": "hi"}], schema={"type": "object"})

    assert out == '{"a": 1}'
    assert sent["url"] == "http://ollama:11434/api/chat"
    assert sent["body"]["model"] == "llama3"
    assert sent["body"]["format"] == {"type": "object"}
    assert sent["body"]["stream"] is False
    assert sent["body"]["options"]["temperature"] == 0


def test_asks_for_plain_json_without_a_schema():
    sent = {}

    def post(url, *, json, timeout):
        sent["body"] = json
        return _ok()

    OllamaLLM(post=post).chat([{"role": "user", "content": "hi"}])
    assert sent["body"]["format"] == "json"


def test_server_down_is_unavailable():
    def post(*args, **kwargs):
        raise requests.ConnectionError("refused")

    with pytest.raises(LLMUnavailable, match="ollama serve"):
        OllamaLLM(post=post).chat([])


def test_missing_model_is_unavailable():
    llm = OllamaLLM("llama3", post=lambda *a, **k: FakeResponse(404, text="model not found"))
    with pytest.raises(LLMUnavailable, match="ollama pull llama3"):
        llm.chat([])


def test_server_error_is_an_llm_error_but_not_unavailable():
    llm = OllamaLLM(post=lambda *a, **k: FakeResponse(500, text="boom"))
    with pytest.raises(LLMError) as err:
        llm.chat([])
    assert not isinstance(err.value, LLMUnavailable)


def test_timeout_is_an_llm_error():
    def post(*args, **kwargs):
        raise requests.Timeout("slow")

    with pytest.raises(LLMError, match="longer than"):
        OllamaLLM(post=post).chat([])


def test_unexpected_body_is_an_llm_error():
    llm = OllamaLLM(post=lambda *a, **k: FakeResponse(200, payload={"oops": True}))
    with pytest.raises(LLMError, match="Unexpected response"):
        llm.chat([])


def _groq_ok(content='{"a": 1}'):
    return FakeResponse(payload={"choices": [{"message": {"content": content}}]})


def test_groq_sends_an_authorized_json_request():
    sent = {}

    def post(url, *, json, headers, timeout):
        sent.update(url=url, body=json, headers=headers)
        return _groq_ok()

    llm = GroqLLM(
        "llama-3.1-8b-instant", "https://api.groq.com/openai/v1/", api_key="sk-x", post=post
    )
    out = llm.chat([{"role": "user", "content": "hi"}], schema={"type": "object"})

    assert out == '{"a": 1}'
    assert sent["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert sent["headers"]["Authorization"] == "Bearer sk-x"
    assert sent["body"]["model"] == "llama-3.1-8b-instant"
    assert sent["body"]["response_format"] == {"type": "json_object"}
    assert sent["body"]["temperature"] == 0


def test_groq_bad_key_is_unavailable():
    llm = GroqLLM(api_key="bad", post=lambda *a, **k: FakeResponse(401, text="invalid api key"))
    with pytest.raises(LLMUnavailable, match="GROQ_API_KEY"):
        llm.chat([])


def test_groq_server_error_is_an_llm_error():
    llm = GroqLLM(api_key="sk-x", post=lambda *a, **k: FakeResponse(500, text="boom"))
    with pytest.raises(LLMError) as err:
        llm.chat([])
    assert not isinstance(err.value, LLMUnavailable)


def test_groq_unexpected_body_is_an_llm_error():
    llm = GroqLLM(api_key="sk-x", post=lambda *a, **k: FakeResponse(200, payload={"oops": True}))
    with pytest.raises(LLMError, match="Unexpected response"):
        llm.chat([])


def test_get_llm_selects_groq_with_a_key(monkeypatch):
    monkeypatch.setenv("WANDERWISE_LLM_PROVIDER", "groq")
    monkeypatch.setenv("WANDERWISE_LLM_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_API_KEY", "sk-test")
    llm = get_llm()
    assert isinstance(llm, GroqLLM)
    assert (llm.model, llm.api_key) == ("llama-3.3-70b-versatile", "sk-test")


def test_get_llm_groq_without_a_key_is_unavailable(monkeypatch):
    monkeypatch.setenv("WANDERWISE_LLM_PROVIDER", "groq")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(LLMUnavailable, match="GROQ_API_KEY"):
        get_llm()


def test_get_llm_reads_the_environment(monkeypatch):
    monkeypatch.setenv("WANDERWISE_LLM_MODEL", "phi3")
    monkeypatch.setenv("WANDERWISE_OLLAMA_URL", "http://gpu-box:11434")
    llm = get_llm()
    assert isinstance(llm, OllamaLLM)
    assert (llm.model, llm.base_url) == ("phi3", "http://gpu-box:11434")


def test_get_llm_rejects_an_unknown_provider(monkeypatch):
    monkeypatch.setenv("WANDERWISE_LLM_PROVIDER", "mystery")
    with pytest.raises(LLMUnavailable, match="Unknown LLM provider"):
        get_llm()


TOOLS = [{"type": "function", "function": {"name": "lighten_day", "parameters": {}}}]


def test_groq_returns_the_tool_calls():
    sent = {}
    tool_call = {"id": "1", "function": {"name": "lighten_day", "arguments": '{"date": "x"}'}}

    def post(url, *, json, headers, timeout):
        sent.update(json)
        message = {"content": None, "tool_calls": [tool_call]}
        return FakeResponse(payload={"choices": [{"message": message}]})

    calls = GroqLLM(api_key="sk-x", post=post).choose_tools([], TOOLS)

    assert calls == [ToolCall("lighten_day", '{"date": "x"}')]
    assert sent["tools"] == TOOLS
    assert sent["tool_choice"] == "required"
    assert "response_format" not in sent  # JSON mode and tools don't go together


def test_a_functions_prefix_on_the_tools_name_is_dropped():
    """gpt-oss sometimes writes "functions.cannot_do" for "cannot_do"."""
    tool_call = {"function": {"name": "functions.cannot_do", "arguments": "{}"}}
    body = {"choices": [{"message": {"tool_calls": [tool_call]}}]}
    llm = GroqLLM(api_key="sk-x", post=lambda *a, **k: FakeResponse(200, body))
    assert [c.name for c in llm.choose_tools([], [])] == ["cannot_do"]


def test_groq_may_choose_no_tool():
    assert GroqLLM(api_key="sk-x", post=lambda *a, **k: _groq_ok("hi")).choose_tools([], []) == []


def test_a_tool_call_groq_refuses_counts_as_none():
    refused = FakeResponse(400, text='{"error": {"code": "tool_use_failed"}}')
    assert GroqLLM(api_key="sk-x", post=lambda *a, **k: refused).choose_tools([], TOOLS) == []


def test_ollama_has_no_tool_calling():
    with pytest.raises(LLMUnavailable):
        OllamaLLM().choose_tools([], TOOLS)
