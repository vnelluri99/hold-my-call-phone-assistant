"""Carries one phone call over a Twilio Conversation Relay WebSocket.

Twilio does the listening and speaking. We receive what was said as text and send text back.
Messages: https://www.twilio.com/docs/voice/conversationrelay/websocket-messages
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Protocol

from fastapi import WebSocket, WebSocketDisconnect

from .gym import MockGym
from .speech import for_voice, from_voice
from .tool_agent import AgentTurn

log = logging.getLogger(__name__)


class Party(Protocol):
    """Whoever we are playing on this call."""

    def on_line(self, line: str | None) -> AgentTurn: ...
    def on_keys(self, digits: str) -> AgentTurn: ...
    def interrupted(self, heard: str) -> None: ...


@dataclass
class Timing:
    # A menu arrives as several sentences. Wait this long for more before answering.
    quiet_s: float = 0.7
    # How long the other side may say nothing before we ask if they are there.
    silence_s: float = 9.0
    words_per_s: float = 2.5
    max_call_s: float = 300.0

    def to_speak(self, text: str) -> float:
        """Twilio does not say when speech has finished, so estimate it."""
        return len(for_voice(text).split()) / self.words_per_s


class AgentParty:
    """An agent on the phone. It listens to speech and ignores key presses."""

    def __init__(self, agent):
        self.agent = agent

    def on_line(self, line: str | None) -> AgentTurn:
        return self.agent.on_line(line)

    def on_keys(self, digits: str) -> AgentTurn:
        return AgentTurn()

    def interrupted(self, heard: str) -> None:
        self.agent.interrupted(heard)


class GymParty:
    """The mock gym on the phone."""

    def __init__(self, gym: MockGym):
        self.gym = gym

    def on_line(self, line: str | None) -> AgentTurn:
        return self._turn(self.gym.hear(line) if line else None)

    def on_keys(self, digits: str) -> AgentTurn:
        return self._turn(self.gym.press(digits))

    def interrupted(self, heard: str) -> None:
        pass

    def _turn(self, line: str | None) -> AgentTurn:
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
        await ws.send_json({"type": "end"})
    except (WebSocketDisconnect, RuntimeError) as error:
        # Sending on a socket the other side just closed.
        log.info("Call closed while speaking: %s", type(error).__name__)
    finally:
        reader.cancel()


async def _read(ws: WebSocket, inbox: asyncio.Queue) -> None:
    try:
        while True:
            await inbox.put(await ws.receive_json())
    except (WebSocketDisconnect, RuntimeError):
        await inbox.put(None)


async def _converse(ws, party: Party, timing: Timing, inbox: asyncio.Queue, greeting: str) -> None:
    clock = asyncio.get_running_loop()
    heard: list[str] = []
    silent_at = clock.time() + timing.to_speak(greeting) + timing.silence_s
    while True:
        wait = timing.quiet_s if heard else max(0.0, silent_at - clock.time())
        try:
            message = await asyncio.wait_for(inbox.get(), wait)
        except TimeoutError:
            line = from_voice(" ".join(heard)) if heard else None
            heard = []
            # Claude's client is blocking, so keep it off the event loop.
            turn = await asyncio.to_thread(party.on_line, line)
        else:
            if message is None:
                return
            kind = message.get("type")
            if kind == "prompt" and message.get("last", True):
                heard.append(message.get("voicePrompt", "").strip())
                heard = [h for h in heard if h]
                continue
            elif kind == "dtmf":
                turn = await asyncio.to_thread(party.on_keys, message.get("digit", ""))
            elif kind == "interrupt":
                party.interrupted(message.get("utteranceUntilInterrupt", ""))
                continue
            else:
                if kind == "error":
                    log.error("Twilio reported: %s", message.get("description"))
                continue

        if turn.speech:
            await ws.send_json({"type": "text", "token": for_voice(turn.speech), "last": True})
        if turn.keys:
            await ws.send_json({"type": "sendDigits", "digits": turn.keys})
        speaking = timing.to_speak(turn.speech)
        if turn.hang_up:
            await asyncio.sleep(speaking)
            await ws.send_json({"type": "end"})
            return
        silent_at = clock.time() + speaking + timing.silence_s
