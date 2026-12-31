"""The part every agent shares: hear a line, let Claude use its tools, then speak."""

import re
import time
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .brain import Brain, BrainError, Reply, ToolCall

MAX_TOOL_ROUNDS = 4

Say = Callable[[str], None]


class Event(BaseModel):
    who: Literal["rep", "caller", "agent", "keys", "check"]
    text: str
    allowed: bool | None = None
    at: float = Field(default_factory=time.time)


class AgentTurn(BaseModel):
    speech: str = ""
    keys: str = ""
    hang_up: bool = False
    first_words_s: float | None = None


def tool(name: str, description: str, properties: dict) -> dict:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


def plain(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def say_nothing(words: str) -> None:
    pass


_SENTENCE = re.compile(r".+?[.!?]+[\"')]*\s+", re.S)


class Speaker:
    """Releases one sentence at a time, once the agent's own check clears it.

    A sentence that may not be spoken is held, because the next one can change its meaning:
    "Okay." alone is a yes, "Okay. Please cancel it." is not. Whatever is still held when the
    turn ends is replaced.
    """

    def __init__(self, agent: "ToolAgent", say: Say):
        self.spoken: list[str] = []
        self.first_words_s: float | None = None
        self._agent = agent
        self._say = say
        self._started = time.perf_counter()
        self._arriving = ""
        self._held = ""

    def feed(self, piece: str) -> None:
        self._arriving += piece
        while sentence := _SENTENCE.match(self._arriving):
            self._arriving = self._arriving[sentence.end() :]
            self._offer(sentence.group())

    def end_of_reply(self) -> None:
        words, self._arriving = self._arriving, ""
        self._offer(words + " ")

    def finish(self) -> None:
        if words := self._held.strip():
            self._held = ""
            self.say_exactly(self._agent.instead_of(words))

    def say_exactly(self, words: str) -> None:
        if self.first_words_s is None:
            self.first_words_s = time.perf_counter() - self._started
        self.spoken.append(words)
        self._say(words)

    def _offer(self, words: str) -> None:
        self._held += words
        if self._held.strip() and self._agent.may_say(self._held):
            words, self._held = self._held, ""
            self.say_exactly(words.strip())


class ToolAgent:
    """Subclasses add tools as `_tool_<name>` methods that return (ok, message for the model)."""

    tag: Literal["rep", "caller"]
    goodbye: str

    def __init__(self, system: str, tools: list[dict], brain: Brain):
        self.brain = brain
        self.events: list[Event] = []
        self.error = ""
        self._system = system
        self._tools = tools
        self._messages: list[dict] = []
        self._heard = ""
        self._last_line = ""

    def on_line(self, line: str | None, say: Say = say_nothing) -> AgentTurn:
        """Handle one line from the other side, where None means silence.

        `say` gets each sentence as soon as it is cleared, while Claude is still writing the rest.
        """
        self._hear(line)
        turn = AgentTurn()
        speaker = Speaker(self, say)
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                reply = self.brain.reply(self._system, self._tools, self._messages, speaker.feed)
                if content := _replay(reply):
                    self._messages.append({"role": "assistant", "content": content})
                results = [self._run(call, turn) for call in reply.tool_calls]
                speaker.end_of_reply()
                if not results:
                    break
                self._messages.append({"role": "user", "content": results})
                if turn.speech or turn.keys or turn.hang_up:
                    break
            else:
                raise BrainError("Too many steps without speaking")
        except BrainError as error:
            self.error = str(error)
            self._check(False, self.error)
            self.failed()
            speaker.say_exactly(self.goodbye)
            turn = AgentTurn(hang_up=True)
        else:
            speaker.finish()
            if turn.speech:  # exact words chosen by a tool
                speaker.say_exactly(turn.speech)

        turn.speech = " ".join(speaker.spoken)
        turn.first_words_s = speaker.first_words_s
        if turn.speech:
            self.events.append(Event(who="agent", text=turn.speech))
        if turn.keys:
            self.events.append(Event(who="keys", text=turn.keys))
        return turn

    def interrupted(self, heard: str) -> None:
        """The other side talked over us, so they missed the rest of our last line."""
        self._note(f"You were cut off. They heard only: {heard!r}")

    def may_say(self, words: str) -> bool:
        return True

    def instead_of(self, words: str) -> str:
        """What to say in place of words that may not be spoken."""
        raise NotImplementedError

    def failed(self) -> None:
        """The model could not answer, and the call is about to end."""

    def _hear(self, line: str | None) -> None:
        self._last_line = line or ""
        if line:
            self._heard += "\n" + line
            self.events.append(Event(who=self.tag, text=line))
        content = f"<{self.tag}>{line}</{self.tag}>" if line else "<silence/>"
        self._messages.append({"role": "user", "content": content})

    def _say(self, speech: str, say: Say, hang_up: bool = False) -> AgentTurn:
        """Speak fixed words without asking the model."""
        say(speech)
        self.events.append(Event(who="agent", text=speech))
        return AgentTurn(speech=speech, hang_up=hang_up)

    def _note(self, text: str) -> None:
        self._messages.append({"role": "user", "content": f"<note>{text}</note>"})

    def _run(self, call: ToolCall, turn: AgentTurn) -> dict:
        try:
            ok, message = getattr(self, f"_tool_{call.name}", _unknown)(call.input, turn)
        except ValidationError:
            ok, message = False, "Those inputs are not valid."
        return {
            "type": "tool_result",
            "tool_use_id": call.id,
            "content": message,
            "is_error": not ok,
        }

    def _check(self, allowed: bool, text: str) -> None:
        self.events.append(Event(who="check", text=text, allowed=allowed))


def _unknown(raw: dict, turn: AgentTurn) -> tuple[bool, str]:
    return False, "There is no such tool."


def _replay(reply: Reply) -> Any:
    """The reply as the next request must repeat it. Empty when the model said nothing."""
    if reply.content is not None:
        return reply.content
    blocks: list[dict] = [{"type": "text", "text": reply.text}] if reply.text else []
    blocks += [{"type": "tool_use", **call.model_dump()} for call in reply.tool_calls]
    return blocks
