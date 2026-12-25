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

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]
    id: str = ""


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


class LLMProvider(ABC):
    """What the loop needs, and nothing else."""

    model: str

    @abstractmethod
    async def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Completion:
        """One round trip: messages plus tool schemas in, text or tool calls out."""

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

    async def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Completion:
        from google.genai import types

        system = "\n\n".join(m.content for m in messages if m.role == "system")
        contents = _to_gemini_contents(messages)

        declarations = [
            types.FunctionDeclaration(
                name=t["name"], description=t["description"], parameters=t["parameters"]
            )
            for t in tools
        ]
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=self.temperature,
            tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        )

        response = await self._client.aio.models.generate_content(
            model=self.model, contents=contents, config=config
        )

        calls: list[ToolCall] = []
        text_parts: list[str] = []
        for candidate in response.candidates or []:
            for part in (candidate.content.parts or []) if candidate.content else []:
                if getattr(part, "function_call", None):
                    fc = part.function_call
                    calls.append(ToolCall(name=fc.name, arguments=dict(fc.args or {}), id=fc.name))
                elif getattr(part, "text", None):
                    text_parts.append(part.text)

        usage = response.usage_metadata
        return Completion(
            text="".join(text_parts).strip(),
            tool_calls=calls,
            prompt_tokens=getattr(usage, "prompt_token_count", 0) or 0,
            completion_tokens=getattr(usage, "candidates_token_count", 0) or 0,
        )

    def price_per_million(self) -> tuple[float, float]:
        # Gemini 2.5 Flash published paid rate; the free tier bills nothing but
        # the eval table reports what the usage would cost.
        return (0.30, 2.50)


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
                parts.append({"function_call": {"name": call.name, "args": call.arguments}})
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

        response = await self._client.chat.completions.create(
            model=self.model,
            messages=payload,
            temperature=self.temperature,
            tools=[{"type": "function", "function": t} for t in tools] or None,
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
