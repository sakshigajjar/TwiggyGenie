"""LLM providers behind one small interface (D8).

Gemini Flash is the default because its structured tool-calling is the
stronger of the two free tiers, and this loop lives or dies on that. But free
tiers rate-limit, and discovering that mid-eval on the last day with the
provider hard-wired would be the expensive version of the mistake. So the
interface is thirty lines and `LLM_PROVIDER` picks the implementation.

Everything above this module speaks in `Message` and `ToolCall`, never in a
vendor's types.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from abc import ABC, abstractmethod
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from app.agent.limits import limits_for
from app.config import get_settings


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]
    id: str = ""
    #: Opaque per-provider data that has to survive a round trip. Gemini 2.5
    #: returns a `thought_signature` with each function call and rejects the
    #: next request if it is not echoed back; other providers ignore this.
    provider_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Message:
    """One turn. `tool_calls` on an assistant message, `tool_call_id` on a result."""

    role: str  # "system" | "user" | "assistant" | "tool"
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""


@dataclass
class Completion:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


#: Free tiers rate-limit at around 10-15 requests a minute, and one eval run
#: makes several hundred calls. Without backoff the run does not fail loudly,
#: it fails *quietly*: the provider raises, the SSE stream ends, and every
#: intent records an empty reply with zero tool calls.
MAX_RETRIES = 4
BASE_BACKOFF_SECONDS = 2.0


def _is_rate_limited(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 503):
        return True
    text = str(exc).lower()
    return "429" in text or "resource_exhausted" in text or "rate limit" in text


class _RateLimiter:
    """A sliding window, so pacing only bites when it is actually needed.

    The first version enforced a fixed gap between every call, which was
    right for the eval harness and wrong for everything else. One person
    chatting makes about eight model calls in a turn — comfortably under a
    15/minute ceiling — and the fixed gap still charged them five seconds
    before each one, adding roughly forty seconds of invented latency to
    every conversation on the live site.

    A window fixes that without giving up the protection: requests go
    straight through until the last sixty seconds are full, and only then
    does anyone wait. A single user never waits at all; a forty-intent eval
    run is paced exactly at the limit.

    Backoff alone was never enough on its own, which is why this exists.
    Backoff reacts *after* a 429, and the free tier answers one with "retry
    in 44s" — so a run that trips the limit spends its time asleep and still
    loses work to the retry cap.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._recent: deque[float] = deque()

    def _limit(self) -> int:
        settings = get_settings()
        # The configured value is a ceiling, not the truth. Honour whichever
        # of it and the model's published limit is stricter.
        known = limits_for(settings.llm_provider, settings.llm_model).requests_per_minute
        return min(settings.llm_requests_per_minute, known)

    async def wait(self) -> None:
        limit = self._limit()
        if limit <= 0:
            return
        while True:
            async with self._lock:
                now = time.monotonic()
                while self._recent and now - self._recent[0] >= 60.0:
                    self._recent.popleft()
                if len(self._recent) < limit:
                    self._recent.append(now)
                    return
                sleep_for = 60.0 - (now - self._recent[0])
            slept = max(0.05, sleep_for)
            await asyncio.sleep(slept)
            pacing_ms.set(pacing_ms.get() + slept * 1000)


#: Milliseconds the limiter has made the current turn wait. Our own pacing
#: is not the system's latency, so it is measured and subtracted rather than
#: estimated away in a footnote.
pacing_ms: ContextVar[float] = ContextVar("pacing_ms", default=0.0)


_limiter = _RateLimiter()


async def with_retries(call, label: str = "llm"):
    """Retry a provider call on rate limits, with exponential backoff.

    Jittered so two concurrent eval workers do not synchronise and retry into
    the same limit together.
    """
    last: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            await _limiter.wait()
            return await call()
        except Exception as exc:
            if not _is_rate_limited(exc) or attempt == MAX_RETRIES - 1:
                raise
            last = exc
            delay = BASE_BACKOFF_SECONDS * (2**attempt) + random.uniform(0, 1)
            await asyncio.sleep(delay)
    raise last if last else RuntimeError(f"{label} failed")


class LLMProvider(ABC):
    """What the loop needs, and nothing else."""

    model: str

    @abstractmethod
    async def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Completion:
        """One round trip: messages plus tool schemas in, text or tool calls out."""

    def supports_streaming(self) -> bool:
        """Whether `stream_complete` does anything useful.

        Default no, so a provider that has not implemented it still works —
        the loop falls back to `complete` and the reply simply arrives whole.
        """
        return False

    async def stream_complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        on_text,
    ) -> Completion:
        """Like `complete`, but awaits `on_text(chunk)` as text arrives.

        Returns the same Completion, so the caller's logic is unchanged
        whether it streamed or not.
        """
        return await self.complete(messages, tools)

    @abstractmethod
    def price_per_million(self) -> tuple[float, float]:
        """(input, output) USD per million tokens, for the eval cost column.

        Free tiers still get a real price here. Reporting "$0" because the
        tier happens to be free hides what the system would cost to run, and
        the eval table is meant to be honest about that.
        """


class GeminiProvider(LLMProvider):
    def __init__(self, model: str, api_key: str, temperature: float = 0.2):
        from google import genai

        self.model = model
        self.temperature = temperature
        self._client = genai.Client(api_key=api_key)

    def _request(self, messages: list[Message], tools: list[dict[str, Any]]):
        """Contents and config, shared by the buffered and streaming paths so
        the two can never drift apart."""
        from google.genai import types

        system = "\n\n".join(m.content for m in messages if m.role == "system")
        contents = _to_gemini_contents(messages)
        declarations = [
            types.FunctionDeclaration(
                name=t["name"],
                description=t["description"],
                parameters=_to_gemini_schema(t["parameters"]),
            )
            for t in tools
        ]
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=self.temperature,
            tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        )
        return contents, config

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Completion:
        contents, config = self._request(messages, tools)

        response = await with_retries(
            lambda: self._client.aio.models.generate_content(
                model=self.model, contents=contents, config=config
            ),
            label="gemini",
        )

        calls: list[ToolCall] = []
        text_parts: list[str] = []
        for candidate in response.candidates or []:
            for part in (candidate.content.parts or []) if candidate.content else []:
                if getattr(part, "function_call", None):
                    fc = part.function_call
                    signature = getattr(part, "thought_signature", None)
                    calls.append(
                        ToolCall(
                            name=fc.name,
                            arguments=dict(fc.args or {}),
                            id=fc.id or fc.name,
                            provider_meta=({"thought_signature": signature} if signature else {}),
                        )
                    )
                elif getattr(part, "text", None):
                    text_parts.append(part.text)

        usage = response.usage_metadata
        return Completion(
            text="".join(text_parts).strip(),
            tool_calls=calls,
            prompt_tokens=getattr(usage, "prompt_token_count", 0) or 0,
            completion_tokens=getattr(usage, "candidates_token_count", 0) or 0,
        )

    def supports_streaming(self) -> bool:
        return True

    async def stream_complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        on_text,
    ) -> Completion:
        """Stream a turn, handing each text chunk to `on_text` as it lands.

        Function calls arrive in the same stream as text, so this collects
        both and returns the identical Completion `complete` would — the
        loop cannot tell the difference and does not need to.

        Text is emitted as it arrives rather than buffered, which means a
        chunk may be sent before we discover the model also wants a tool.
        That is fine in practice: this provider emits a preamble or a tool
        call, rarely both, and a stray sentence before a tool call reads as
        the agent thinking out loud.
        """
        contents, config = self._request(messages, tools)

        async def run():
            calls: list[ToolCall] = []
            text_parts: list[str] = []
            prompt_tokens = completion_tokens = 0

            stream = await self._client.aio.models.generate_content_stream(
                model=self.model, contents=contents, config=config
            )
            async for chunk in stream:
                for candidate in chunk.candidates or []:
                    parts = (candidate.content.parts or []) if candidate.content else []
                    for part in parts:
                        if getattr(part, "function_call", None):
                            fc = part.function_call
                            signature = getattr(part, "thought_signature", None)
                            calls.append(
                                ToolCall(
                                    name=fc.name,
                                    arguments=dict(fc.args or {}),
                                    id=fc.id or fc.name,
                                    provider_meta=(
                                        {"thought_signature": signature} if signature else {}
                                    ),
                                )
                            )
                        elif getattr(part, "text", None):
                            text_parts.append(part.text)
                            await on_text(part.text)
                usage = getattr(chunk, "usage_metadata", None)
                if usage:
                    prompt_tokens = getattr(usage, "prompt_token_count", 0) or prompt_tokens
                    completion_tokens = (
                        getattr(usage, "candidates_token_count", 0) or completion_tokens
                    )

            return Completion(
                text="".join(text_parts).strip(),
                tool_calls=calls,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )

        return await with_retries(run, label="gemini-stream")

    def price_per_million(self) -> tuple[float, float]:
        # Gemini 2.5 Flash published paid rate; the free tier bills nothing but
        # the eval table reports what the usage would cost.
        return (0.30, 2.50)


#: Gemini accepts a strict subset of JSON Schema and rejects the whole
#: request — not just the unknown key — if anything else appears. MCP tools
#: emit full JSON Schema from Pydantic, so every declaration has to be
#: translated down to this.
_GEMINI_SCHEMA_KEYS = frozenset(
    {"type", "description", "enum", "items", "properties", "required", "nullable", "format"}
)


def _to_gemini_schema(schema: dict[str, Any], defs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reduce a JSON Schema to the subset Gemini will accept.

    Three things Pydantic emits that Gemini rejects outright:

    * ``additionalProperties`` — dropped.
    * ``$ref`` / ``$defs`` — inlined, because Gemini has no reference
      resolver and simply fails.
    * ``anyOf: [X, {"type": "null"}]`` — how Pydantic spells ``X | None``.
      Flattened to ``X`` with ``nullable: true``.

    Getting this wrong is a 400 on every single call, so it is worth the
    thirty lines rather than hand-trimming each tool's schema.
    """
    defs = defs if defs is not None else schema.get("$defs", {})

    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        inlined = dict(defs.get(name, {}))
        inlined.update({k: v for k, v in schema.items() if k != "$ref"})
        return _to_gemini_schema(inlined, defs)

    # `X | None` arrives as a two-branch anyOf. Keep the real branch.
    if "anyOf" in schema:
        branches = [b for b in schema["anyOf"] if b.get("type") != "null"]
        nullable = len(branches) != len(schema["anyOf"])
        if len(branches) == 1:
            reduced = _to_gemini_schema(branches[0], defs)
            if nullable:
                reduced["nullable"] = True
            if "description" in schema:
                reduced.setdefault("description", schema["description"])
            return reduced
        # A genuine union of several real types: Gemini has no equivalent, so
        # fall back to a free-form string rather than failing the request.
        return {"type": "string", "description": schema.get("description", "")}

    cleaned = {k: v for k, v in schema.items() if k in _GEMINI_SCHEMA_KEYS}

    if "properties" in cleaned:
        cleaned["properties"] = {
            name: _to_gemini_schema(sub, defs) for name, sub in cleaned["properties"].items()
        }
    if "items" in cleaned:
        cleaned["items"] = _to_gemini_schema(cleaned["items"], defs)

    cleaned.setdefault("type", "object" if "properties" in cleaned else "string")
    return cleaned


def _to_gemini_contents(messages: list[Message]) -> list[dict[str, Any]]:
    """Map our messages onto Gemini's content format.

    Gemini has no "tool" role: a tool result is a user-role part carrying a
    functionResponse. Getting this wrong makes the model re-call the same tool
    forever, which is the classic way these loops burn a rate limit.
    """
    contents: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            continue
        if message.role == "user":
            contents.append({"role": "user", "parts": [{"text": message.content}]})
        elif message.role == "assistant":
            parts: list[dict[str, Any]] = []
            if message.content:
                parts.append({"text": message.content})
            for call in message.tool_calls:
                # The signature must come back exactly as it was issued, or
                # Gemini 2.5 rejects the whole request.
                part: dict[str, Any] = {
                    "function_call": {"name": call.name, "args": call.arguments}
                }
                signature = call.provider_meta.get("thought_signature")
                if signature:
                    part["thought_signature"] = signature
                parts.append(part)
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif message.role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "function_response": {
                                "name": message.name,
                                "response": _as_dict(message.content),
                            }
                        }
                    ],
                }
            )
    return contents


class GroqProvider(LLMProvider):
    """Fallback. OpenAI-shaped tool calling."""

    def __init__(self, model: str, api_key: str, temperature: float = 0.2):
        from groq import AsyncGroq

        self.model = model
        self.temperature = temperature
        self._client = AsyncGroq(api_key=api_key)

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Completion:
        payload = []
        for message in messages:
            if message.role == "tool":
                payload.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "name": message.name,
                        "content": message.content,
                    }
                )
            elif message.role == "assistant" and message.tool_calls:
                payload.append(
                    {
                        "role": "assistant",
                        "content": message.content or None,
                        "tool_calls": [
                            {
                                "id": c.id,
                                "type": "function",
                                "function": {
                                    "name": c.name,
                                    "arguments": json.dumps(c.arguments),
                                },
                            }
                            for c in message.tool_calls
                        ],
                    }
                )
            else:
                payload.append({"role": message.role, "content": message.content})

        response = await with_retries(
            lambda: self._client.chat.completions.create(
                model=self.model,
                messages=payload,
                temperature=self.temperature,
                tools=[{"type": "function", "function": t} for t in tools] or None,
            ),
            label="groq",
        )
        choice = response.choices[0].message
        calls = [
            ToolCall(name=c.function.name, arguments=_as_dict(c.function.arguments), id=c.id)
            for c in (choice.tool_calls or [])
        ]
        usage = response.usage
        return Completion(
            text=(choice.content or "").strip(),
            tool_calls=calls,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        )

    def price_per_million(self) -> tuple[float, float]:
        return (0.15, 0.60)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {"result": str(value)}
    return parsed if isinstance(parsed, dict) else {"result": parsed}


def get_provider() -> LLMProvider:
    """Build the configured provider. Raises a readable error if unconfigured."""
    settings = get_settings()
    if settings.llm_provider == "groq":
        if not settings.groq_api_key:
            raise RuntimeError("LLM_PROVIDER=groq but GROQ_API_KEY is not set.")
        return GroqProvider(settings.llm_model, settings.groq_api_key, settings.llm_temperature)

    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set. Add it to .env, or set LLM_PROVIDER=groq.")
    return GeminiProvider(settings.llm_model, settings.gemini_api_key, settings.llm_temperature)
