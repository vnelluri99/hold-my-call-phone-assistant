"""The part every agent shares: hear a line, let Claude use its tools, then speak."""

from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from .brain import Brain, BrainError, Reply, ToolCall

MAX_TOOL_ROUNDS = 4


class Event(BaseModel):
    who: Literal["rep", "caller", "agent", "keys", "check"]
    text: str
    allowed: bool | None = None


class AgentTurn(BaseModel):
    speech: str = ""
    keys: str = ""
    hang_up: bool = False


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

    def on_line(self, line: str | None) -> AgentTurn:
        """Handle one line from the other side, where None means silence."""
        self._hear(line)
        turn = AgentTurn()
        words: list[str] = []
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                reply = self.brain.reply(self._system, self._tools, self._messages)
                self._messages.append({"role": "assistant", "content": _replay(reply)})
                results = [self._run(call, turn) for call in reply.tool_calls]
                if reply.text:
                    words.append(reply.text)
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
            return self._say(self.goodbye, hang_up=True)

        # A tool may set the exact words to speak. Those replace whatever the model wrote.
        speech = turn.speech or " ".join(words)
        turn.speech = self.screened(speech) if speech else ""
        if turn.speech:
            self.events.append(Event(who="agent", text=turn.speech))
        if turn.keys:
            self.events.append(Event(who="keys", text=turn.keys))
        return turn

    def interrupted(self, heard: str) -> None:
        """The other side talked over us, so they missed the rest of our last line."""
        self._note(f"You were cut off. They heard only: {heard!r}")

    def screened(self, speech: str) -> str:
        return speech

    def failed(self) -> None:
        """The model could not answer, and the call is about to end."""

    def _hear(self, line: str | None) -> None:
        self._last_line = line or ""
        if line:
            self._heard += "\n" + line
            self.events.append(Event(who=self.tag, text=line))
        content = f"<{self.tag}>{line}</{self.tag}>" if line else "<silence/>"
        self._messages.append({"role": "user", "content": content})

    def _say(self, speech: str, hang_up: bool = False) -> AgentTurn:
        """Speak fixed words that did not come from the model."""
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
    if reply.content is not None:
        return reply.content
    blocks: list[dict] = [{"type": "text", "text": reply.text}] if reply.text else []
    blocks += [{"type": "tool_use", **call.model_dump()} for call in reply.tool_calls]
    return blocks or [{"type": "text", "text": "(said nothing)"}]
