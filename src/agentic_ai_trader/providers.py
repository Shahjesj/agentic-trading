"""Pluggable LLM provider layer.

One common interface; the user plugs in ANY provider's key via environment
variables only. Keys are never hardcoded, never stored in the repo, and never
written to logs (see ``redact`` and the tests).

Supported providers:
  - gemini    -> Google Gemini   (GEMINI_API_KEY)
  - openai    -> OpenAI          (OPENAI_API_KEY)
  - anthropic -> Anthropic Claude (ANTHROPIC_API_KEY)
  - local     -> no key, built-in rule-based engine (always available)

If no key is set for the requested provider, the caller gets the local
fallback and is told so — the system keeps working with zero keys.
"""
from __future__ import annotations

import json
import os
import re

import httpx

ENV_VARS = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
# Broker keys are also secrets — redact their values out of any log text.
BROKER_ENV_VARS = [
    "APCA_API_KEY_ID", "APCA_API_SECRET_KEY",
    "ALPACA_API_KEY", "ALPACA_API_SECRET",
    "KITE_API_KEY", "KITE_ACCESS_TOKEN",
    "UPSTOX_API_KEY", "ANGEL_API_KEY", "ANGEL_JWT",
]
ALL_PROVIDERS = ["gemini", "openai", "anthropic", "local"]

_KEY_RE = re.compile(r"(sk-[A-Za-z0-9\-_]{4,}|AIza[0-9A-Za-z\-_]{10,}|sk-ant-[A-Za-z0-9\-_]{4,})")


def redact(text: str) -> str:
    """Scrub anything that looks like an API key out of log text."""
    if not text:
        return text
    out = _KEY_RE.sub("[REDACTED-KEY]", text)
    for env_var in list(ENV_VARS.values()) + BROKER_ENV_VARS:
        value = os.environ.get(env_var)
        if value and len(value) > 6 and value in out:
            out = out.replace(value, "[REDACTED-KEY]")
    return out


class ProviderResult:
    def __init__(self, text: str, provider: str, model: str = ""):
        self.text = text
        self.provider = provider
        self.model = model


class BaseProvider:
    name = "base"

    @property
    def available(self) -> bool:
        return False

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        raise NotImplementedError


class LocalProvider(BaseProvider):
    """No-key fallback. Rules live in the agents; the LLM call is a no-op
    returning an empty string so agents know to use their rule-based path."""

    name = "local"

    @property
    def available(self) -> bool:
        return True

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        return ProviderResult(text="", provider="local", model="rule-based")


class _RestProvider(BaseProvider):
    """Shared HTTP plumbing for the three cloud providers."""

    def _post(self, url: str, headers: dict, payload: dict, timeout: float = 30.0) -> dict:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            return resp.json()


class GeminiProvider(_RestProvider):
    name = "gemini"
    model = "gemini-2.0-flash"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        parts = ([{"text": system}] if system else []) + [{"text": prompt}]
        data = self._post(
            url,
            {"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
            {"contents": [{"parts": parts}]},
        )
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return ProviderResult(text=text, provider="gemini", model=self.model)


class OpenAIProvider(_RestProvider):
    name = "openai"
    model = "gpt-4o-mini"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}
        ]
        data = self._post(
            "https://api.openai.com/v1/chat/completions",
            {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            {"model": self.model, "messages": messages, "temperature": 0.2},
        )
        text = data["choices"][0]["message"]["content"]
        return ProviderResult(text=text, provider="openai", model=self.model)


class AnthropicProvider(_RestProvider):
    name = "anthropic"
    model = "claude-3-5-haiku-latest"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        data = self._post(
            "https://api.anthropic.com/v1/messages",
            {
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            {
                "model": self.model,
                "max_tokens": 512,
                "system": system or "You are a helpful financial analysis assistant.",
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        text = "".join(block.get("text", "") for block in data.get("content", []))
        return ProviderResult(text=text, provider="anthropic", model=self.model)


_PROVIDERS = {
    "gemini": GeminiProvider,
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "local": LocalProvider,
}


def get_provider(name: str, api_key: str | None = None) -> BaseProvider:
    """Return the requested provider; fall back to local when its key is missing.

    Returns a tuple-like provider object; ``provider.name`` tells the caller
    what is *actually* in use, so the UI/log can say so honestly.
    """
    name = (name or "local").lower()
    cls = _PROVIDERS.get(name, LocalProvider)
    if cls is LocalProvider:
        return LocalProvider()
    provider = cls(api_key)
    if name != "local" and not provider.available:
        return LocalProvider()
    return provider


def provider_status() -> dict:
    """Which providers have a key configured (key values never included)."""
    return {
        name: bool(os.environ.get(env_var))
        for name, env_var in ENV_VARS.items()
    } | {"local": True}


def safe_log(message: str) -> str:
    """Return a log-safe version of a message (keys redacted)."""
    return redact(message)


def parse_json_safely(text: str) -> dict | None:
    """Pull a JSON object out of an LLM reply (it may be wrapped in prose)."""
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                return None
    return None
