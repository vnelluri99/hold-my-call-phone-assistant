"""Where the agent's next words come from. Claude in real use, recorded replies in tests."""

from collections.abc import Callable
from typing import Any, Protocol

import anthropic
import httpx2  # the HTTP client inside anthropic
from pydantic import BaseModel

# Dollars per million tokens, December 2026: input, output, cache write, cache read.
# https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {"claude-opus-5-6": (4.00, 20.00, 5.00, 0.20)}


class Usage(BaseModel):
    """What Claude used. A reply that failed part-way is not counted."""

    model: str = ""
    requests: int = 0
    input: int = 0
    output: int = 0
    cache_write: int = 0
    cache_read: int = 0

    def add(self, other: "Usage") -> None:
        self.model = other.model or self.model
        for name in ("requests", "input", "output", "cache_write", "cache_read"):
            setattr(self, name, getattr(self, name) + getattr(other, name))

    @property
    def usd(self) -> float | None:
        if self.model not in PRICES:
            return None
        used = (self.input, self.output, self.cache_write, self.cache_read)
        return sum(n * price for n, price in zip(used, PRICES[self.model], strict=True)) / 1e6

    def __str__(self) -> str:
        read = self.input + self.cache_write + self.cache_read
        cost = "price not known" if self.usd is None else f"about ${self.usd:.3f}"
        return f"{self.requests} requests, {read} tokens in, {self.output} out, {cost}"


class ToolCall(BaseModel):
    id: str
    name: str
    input: dict[str, Any]


class Reply(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = []
    # The content to replay in the next request, unchanged.
    content: Any = None
    usage: Usage = Usage()


class BrainError(Exception):
    """The model gave nothing safe to act on."""


OnText = Callable[[str], None]


class Brain(Protocol):
    def reply(self, system: str, tools: list[dict], messages: list[dict], on_text: OnText) -> Reply:
        """Answer, passing the words to `on_text` piece by piece as they arrive."""


class ClaudeBrain:
    def __init__(self, model: str = "claude-opus-5-6", effort: str = "low", client=None):
        self.model = model
        self.effort = effort
        self.client = client or anthropic.Anthropic()

    def reply(self, system: str, tools: list[dict], messages: list[dict], on_text: OnText) -> Reply:
        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=4000,
                system=system,
                tools=tools,
                messages=messages,
                output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                for piece in stream.text_stream:
                    on_text(piece)
                response = stream.get_final_message()
        except anthropic.APIStatusError as error:
            raise BrainError(f"Claude API error: {error.message}") from error
        except (anthropic.APIConnectionError, httpx2.TransportError) as error:
            raise BrainError("Could not reach Claude") from error
        if response.stop_reason not in ("end_turn", "tool_use"):
            raise BrainError(f"Claude stopped early: {response.stop_reason}")
        calls = [
            ToolCall(id=b.id, name=b.name, input=b.input)
            for b in response.content
            if b.type == "tool_use" and response.stop_reason == "tool_use"
        ]
        text = " ".join(b.text.strip() for b in response.content if b.type == "text")
        used = response.usage
        usage = Usage(
            model=self.model,
            requests=1,
            input=used.input_tokens,
            output=used.output_tokens,
            cache_write=used.cache_creation_input_tokens or 0,
            cache_read=used.cache_read_input_tokens or 0,
        )
        return Reply(text=text.strip(), tool_calls=calls, content=response.content, usage=usage)


class RecordedBrain:
    """Plays back a fixed list of replies, so tests need no key and no network."""

    def __init__(self, replies: list[Reply]):
        self._replies = iter(replies)
        self.seen: list[list[dict]] = []

    def reply(self, system: str, tools: list[dict], messages: list[dict], on_text: OnText) -> Reply:
        self.seen.append(list(messages))
        try:
            reply = next(self._replies)
        except StopIteration:
            raise BrainError("The recording ran out of replies") from None
        on_text(reply.text)
        return reply
