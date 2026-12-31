"""Carries one phone call over a Twilio Conversation Relay WebSocket.

Twilio does the listening and speaking. We receive what was said as text and send text back.
Messages: https://www.twilio.com/docs/voice/conversationrelay/websocket-messages
"""

import asyncio
import logging
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

from fastapi import WebSocket, WebSocketDisconnect

from .errands import Business
from .speech import for_voice, from_voice
from .tool_agent import AgentTurn, Say

log = logging.getLogger(__name__)


class Party(Protocol):
    """Whoever we are playing on this call."""

    def on_line(self, line: str | None, say: Say) -> AgentTurn: ...
    def on_keys(self, digits: str, say: Say) -> AgentTurn: ...
    def interrupted(self, heard: str) -> None: ...
    def time_up(self) -> str:
        """The last words when the call reaches its time limit, if any."""

    def is_mid_thought(self, heard: str) -> bool:
        """Is more of the same turn likely? Then wait longer before answering."""


@dataclass
class Timing:
    # Let Twilio judge from the voice whether someone has finished or is only pausing. It can then
    # answer after 300 ms, and still wait for a caller who needs time.
    # https://www.twilio.com/docs/voice/conversationrelay/turn-detection
    turn_detection: bool = True
    # When it cannot tell, it waits this long.
    unsure_ms: int = 2000
    # Without turn detection, it always waits this long. 600 ms is the shortest it accepts.
    speech_timeout_ms: int = 600
    # A partial transcript means they are still talking. If its final version never comes, stop
    # waiting after this long and use the partial one.
    still_talking_s: float = 4.0
    # Extra wait on our side, in case more is coming. Every bit of it is dead air.
    quiet_s: float = 0.1
    mid_thought_s: float = 0.7
    # How long the other side may say nothing before we ask if they are there.
    silence_s: float = 9.0
    words_per_s: float = 2.5
    max_call_s: float = 300.0
    # The first call may take longer, because some callers need time to speak.
    first_call_s: float = 480.0

    def for_twilio(self) -> dict[str, str]:
        if self.turn_detection:
            turns = {"turnDetection": "true", "speechTimeout": str(self.unsure_ms)}
        else:
            turns = {"speechTimeout": str(self.speech_timeout_ms)}
        return {"partialPrompts": "true", **turns}

    def to_speak(self, text: str) -> float:
        """Twilio does not say when speech has finished, so estimate it."""
        return len(for_voice(text).split()) / self.words_per_s


class Speaks(Protocol):
    def on_line(self, line: str | None, say: Say) -> AgentTurn: ...
    def interrupted(self, heard: str) -> None: ...
    def time_up(self) -> str: ...


class AgentParty:
    """An agent on the phone. It listens to speech and ignores key presses."""

    def __init__(self, agent: Speaks):
        self.agent = agent

    def on_line(self, line: str | None, say: Say) -> AgentTurn:
        return self.agent.on_line(line, say)

    def on_keys(self, digits: str, say: Say) -> AgentTurn:
        return AgentTurn()

    def interrupted(self, heard: str) -> None:
        self.agent.interrupted(heard)

    def time_up(self) -> str:
        return self.agent.time_up()

    def is_mid_thought(self, heard: str) -> bool:
        # A phone menu comes as several sentences, and so does "One moment. Let me look."
        if re.search(r"\bpress (\d|one|two|three)|thank you for calling|moment", heard, re.I):
            return True
        return heard.rstrip()[-1:] not in "?.!"


class GymParty:
    """A practice business on the phone."""

    def __init__(self, gym: Business):
        self.gym = gym

    def on_line(self, line: str | None, say: Say) -> AgentTurn:
        return self._turn(self.gym.hear(line) if line else None, say)

    def on_keys(self, digits: str, say: Say) -> AgentTurn:
        return self._turn(self.gym.press(digits), say)

    def interrupted(self, heard: str) -> None:
        pass

    def time_up(self) -> str:
        return ""

    def is_mid_thought(self, heard: str) -> bool:
        return True  # The agent speaks sentence by sentence, so always let it finish.

    def _turn(self, line: str | None, say: Say) -> AgentTurn:
        if line:
            say(line)
        return AgentTurn(speech=line or "", hang_up=self.gym.ended)


async def receive_setup(ws: WebSocket) -> dict[str, Any]:
    message = await ws.receive_json()
    if message.get("type") != "setup":
        raise ValueError("The first message was not setup")
    return message


async def run_call(ws: WebSocket, party: Party, timing: Timing, greeting: str = "") -> None:
    """Hold the conversation until either side hangs up."""
    inbox: asyncio.Queue[dict | None] = asyncio.Queue()
    reader = asyncio.create_task(_read(ws, inbox))
    try:
        async with asyncio.timeout(timing.max_call_s):
            await _converse(ws, party, timing, inbox, greeting)
    except TimeoutError:
        log.warning("Call reached the time limit")
        await _end(ws, party.time_up(), timing)
    except (WebSocketDisconnect, RuntimeError) as error:
        # Sending on a socket the other side just closed.
        log.info("Call closed while speaking: %s", type(error).__name__)
    finally:
        reader.cancel()


async def _end(ws: WebSocket, last_words: str, timing: Timing) -> None:
    try:
        if last_words:
            await ws.send_json({"type": "text", "token": for_voice(last_words), "last": True})
            await asyncio.sleep(timing.to_speak(last_words))
        await ws.send_json({"type": "end"})
    except (WebSocketDisconnect, RuntimeError):
        log.info("They hung up first")


async def _read(ws: WebSocket, inbox: asyncio.Queue) -> None:
    try:
        while True:
            await inbox.put(await ws.receive_json())
    except (WebSocketDisconnect, RuntimeError):
        await inbox.put(None)


async def _converse(ws, party: Party, timing: Timing, inbox: asyncio.Queue, greeting: str) -> None:
    clock = asyncio.get_running_loop()
    heard = ""  # finished pieces of the line we have not answered yet
    unfinished, unfinished_at = "", 0.0  # the piece they are in the middle of saying
    waiting: deque[dict | None] = deque()  # what arrived while we were talking
    silent_at = clock.time() + timing.to_speak(greeting) + timing.silence_s
    while True:
        if unfinished:
            wait = max(0.0, unfinished_at + timing.still_talking_s - clock.time())
        elif heard:
            wait = timing.mid_thought_s if party.is_mid_thought(heard) else timing.quiet_s
        else:
            wait = max(0.0, silent_at - clock.time())
        try:
            message = waiting.popleft() if waiting else await asyncio.wait_for(inbox.get(), wait)
        except TimeoutError:
            line = from_voice(f"{heard} {unfinished}".strip()) or None
            heard = unfinished = ""
            respond = partial(party.on_line, line)
        else:
            if message is None:
                return
            kind = message.get("type")
            if kind == "dtmf":
                respond = partial(party.on_keys, message.get("digit", ""))
            else:
                if kind == "prompt":
                    words = message.get("voicePrompt", "").strip()
                    if message.get("last", True):
                        heard, unfinished = f"{heard} {words}".strip(), ""
                    else:
                        unfinished, unfinished_at = words, clock.time()
                    silent_at = max(silent_at, clock.time() + timing.silence_s)
                elif kind == "interrupt":
                    party.interrupted(message.get("utteranceUntilInterrupt", ""))
                elif kind == "error":
                    log.error("Twilio reported: %s", message.get("description"))
                continue

        turn, done_at = await _take_turn(ws, respond, timing, inbox, waiting)
        if turn.keys:
            await ws.send_json({"type": "sendDigits", "digits": turn.keys})
        if turn.hang_up:
            await asyncio.sleep(max(0.0, done_at - clock.time()))
            await ws.send_json({"type": "end"})
            return
        silent_at = done_at + timing.silence_s


async def _take_turn(
    ws: WebSocket,
    respond: Callable[[Say], AgentTurn],
    timing: Timing,
    inbox: asyncio.Queue,
    waiting: deque,
) -> tuple[AgentTurn, float]:
    """Speak each sentence as it is cleared, and fall quiet if the other side cuts in.

    If they go on talking before our first word, say nothing: we would be answering half a line.

    Returns the turn and the time at which we expect to have finished speaking.
    """
    clock = asyncio.get_running_loop()
    done_at = clock.time()
    cut_off = started = False

    async def send(words: str, must: bool) -> bool:
        nonlocal done_at, started
        if cut_off and not must:
            return False
        started = True
        await ws.send_json({"type": "text", "token": for_voice(words) + " ", "last": False})
        done_at = max(done_at, clock.time()) + timing.to_speak(words)
        return True

    def say(words: str, must: bool = False) -> bool:
        return asyncio.run_coroutine_threadsafe(send(words, must), clock).result()

    # Claude's client is blocking, so keep it off the event loop.
    turn_task = asyncio.create_task(asyncio.to_thread(respond, say))
    listener = asyncio.create_task(inbox.get())
    try:
        while not turn_task.done():
            await asyncio.wait({turn_task, listener}, return_when=asyncio.FIRST_COMPLETED)
            if listener.done():
                message = listener.result()
                waiting.append(message)
                if message is None or message.get("type") == "interrupt":
                    cut_off = True
                elif message.get("voicePrompt", "").strip() and not started:
                    log.info("Staying quiet: they are still talking")
                    cut_off = True
                listener = asyncio.create_task(inbox.get())
    finally:
        listener.cancel()
    turn = await turn_task
    if turn.speech:
        await ws.send_json({"type": "text", "token": "", "last": True})
    if turn.first_words_s is not None:
        log.info("First words after %.2fs", turn.first_words_s)
    return turn, done_at
