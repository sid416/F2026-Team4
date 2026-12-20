"""Provider-agnostic access to a language model.

Everything outside /ai talks to an `LLM` and never to a provider directly, so swapping the
local model for a hosted one means adding a class here and changing configuration, not
rewriting callers.

Configuration (environment variables):
    WANDERWISE_LLM_PROVIDER   "ollama" (local, default) or "groq" (hosted, free tier)
    WANDERWISE_LLM_MODEL      model name; default "llama3" (ollama) / "openai/gpt-oss-20b" (groq)
    WANDERWISE_OLLAMA_URL     default "http://localhost:11434"
    GROQ_API_KEY              required when the provider is "groq"
    WANDERWISE_GROQ_URL       default "https://api.groq.com/openai/v1"

The local Ollama provider needs ~8 GB of RAM to run an 8B model, which rules out hosting it
on a small box. For a deployed demo set WANDERWISE_LLM_PROVIDER=groq and supply GROQ_API_KEY:
Groq serves the same class of open model behind an OpenAI-compatible API, for free, fast
enough for interactive use. Either way the model's only job is extraction and explanation,
never planning.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol

import requests

DEFAULT_MODEL = "llama3"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_GROQ_URL = "https://api.groq.com/openai/v1"
REQUEST_TIMEOUT = 120  # seconds; the first call also loads the model into memory


class LLMError(RuntimeError):
    """The model was reached but the call failed."""


class LLMBadToolCall(LLMError):
    """The model tried to call a tool in a way its own server refused."""


class LLMUnavailable(LLMError):
    """The model can't be reached at all (server down, model not installed)."""


@dataclass(frozen=True)
class ToolCall:
    """One tool the model chose. `arguments` is its raw JSON text, not checked yet."""

    name: str
    arguments: str


class LLM(Protocol):
    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any] | None = None) -> str:
        """Send a conversation and return the reply text.

        `messages` are {"role": "system" | "user" | "assistant", "content": str}.
        `schema`, when given, is a JSON Schema the reply must follow; providers that support
        structured output enforce it while generating.
        """
        ...

    def choose_tools(
        self, messages: list[dict[str, str]], tools: list[dict[str, Any]]
    ) -> list[ToolCall]:
        """The tools the model wants to call (OpenAI format), usually one or none."""
        ...


class OllamaLLM:
    """A model served by a local Ollama server (https://ollama.com)."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_OLLAMA_URL,
        *,
        timeout: float = REQUEST_TIMEOUT,
        post=requests.post,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._post = post

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any] | None = None) -> str:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": schema if schema is not None else "json",
            # Extraction should be repeatable, not creative.
            "options": {"temperature": 0},
        }
        try:
            resp = self._post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        except requests.ConnectionError as exc:
            raise LLMUnavailable(
                f"Can't reach Ollama at {self.base_url}. Is it running (`ollama serve`)?"
            ) from exc
        except requests.Timeout as exc:
            raise LLMError(f"Ollama took longer than {self.timeout}s to answer.") from exc

        if resp.status_code == 404:
            raise LLMUnavailable(
                f"Ollama has no model named {self.model!r}. Run `ollama pull {self.model}`."
            )
        if resp.status_code != 200:
            raise LLMError(f"Ollama returned HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError(f"Unexpected response from Ollama: {resp.text[:200]}") from exc

    def choose_tools(
        self, messages: list[dict[str, str]], tools: list[dict[str, Any]]
    ) -> list[ToolCall]:
        # llama3, the default local model, has no tool calling.
        raise LLMUnavailable("Tool calling needs the Groq provider (GROQ_API_KEY).")


class GroqLLM:
    """A model served by Groq's free, OpenAI-compatible API (https://groq.com).

    Used for a deployed demo, where running Ollama locally isn't an option. Needs a free
    API key from https://console.groq.com in GROQ_API_KEY.
    """

    def __init__(
        self,
        model: str = DEFAULT_GROQ_MODEL,
        base_url: str = DEFAULT_GROQ_URL,
        *,
        api_key: str,
        timeout: float = REQUEST_TIMEOUT,
        post=requests.post,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._post = post

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any] | None = None) -> str:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            # Extraction should be repeatable, not creative.
            "temperature": 0,
            # JSON mode: the reply is always a valid JSON object. The caller validates it
            # against the schema and retries, so we don't need per-field enforcement here.
            "response_format": {"type": "json_object"},
        }
        content = self._complete(body).get("content")
        if not isinstance(content, str):
            raise LLMError("Unexpected response from Groq: no text in the reply.")
        return content

    def choose_tools(
        self, messages: list[dict[str, str]], tools: list[dict[str, Any]]
    ) -> list[ToolCall]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "tools": tools,
            "tool_choice": "required",
            # Room for the model's reasoning, which counts as part of the reply.
            "max_completion_tokens": 2000,
        }
        if "gpt-oss" in self.model:  # not every model accepts the setting
            body["reasoning_effort"] = "low"
        try:
            calls = self._complete(body).get("tool_calls") or []
        except LLMBadToolCall:
            return []  # the same as choosing nothing
        try:
            functions = [c["function"] for c in calls]
            # gpt-oss sometimes writes "functions.lighten_day" for "lighten_day".
            return [
                ToolCall(f["name"].removeprefix("functions."), f["arguments"]) for f in functions
            ]
        except (KeyError, TypeError, AttributeError) as exc:
            raise LLMError(f"Unexpected tool call from Groq: {str(calls)[:200]}") from exc

    def _complete(self, body: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return the reply message."""
        headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            resp = self._post(
                f"{self.base_url}/chat/completions",
                json=body,
                headers=headers,
                timeout=self.timeout,
            )
        except requests.ConnectionError as exc:
            raise LLMUnavailable(f"Can't reach Groq at {self.base_url}.") from exc
        except requests.Timeout as exc:
            raise LLMError(f"Groq took longer than {self.timeout}s to answer.") from exc

        if resp.status_code in (401, 403):
            raise LLMUnavailable("Groq rejected the API key. Check GROQ_API_KEY.")
        if resp.status_code == 404:
            raise LLMUnavailable(f"Groq has no model named {self.model!r}.")
        if resp.status_code == 400 and "tool_use_failed" in resp.text:
            raise LLMBadToolCall(f"Groq refused the model's tool call: {resp.text[:200]}")
        if resp.status_code != 200:
            raise LLMError(f"Groq returned HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return dict(resp.json()["choices"][0]["message"])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected response from Groq: {resp.text[:200]}") from exc


def get_llm() -> LLM:
    """The configured model. Used by the API as a FastAPI dependency."""
    provider = os.environ.get("WANDERWISE_LLM_PROVIDER", "ollama")
    if provider == "ollama":
        return OllamaLLM(
            model=os.environ.get("WANDERWISE_LLM_MODEL", DEFAULT_MODEL),
            base_url=os.environ.get("WANDERWISE_OLLAMA_URL", DEFAULT_OLLAMA_URL),
        )
    if provider == "groq":
        api_key = os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise LLMUnavailable("GROQ_API_KEY is not set, so the Groq provider can't be used.")
        return GroqLLM(
            model=os.environ.get("WANDERWISE_LLM_MODEL", DEFAULT_GROQ_MODEL),
            base_url=os.environ.get("WANDERWISE_GROQ_URL", DEFAULT_GROQ_URL),
            api_key=api_key,
        )
    raise LLMUnavailable(f"Unknown LLM provider {provider!r}. Supported: ollama, groq.")
