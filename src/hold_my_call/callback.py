"""The callback. It checks who has answered before it says anything about the errand."""

import re
from collections.abc import Callable

from .brain import Usage
from .errand import NAME
from .follow_up import FollowUpAgent
from .intake import clear_yes
from .tool_agent import AgentTurn, Say, say_nothing

_MACHINE = re.compile(
    r"\b(leave (a|your|me a) (message|name)|after the (tone|beep)|voice ?mail|mailbox"
    r"|you('ve| have) reached|(record|leave) your|not available|unavailable"
    r"|(can't|cannot|can not) (come|get|take|answer))\b",
    re.I,
)
_NO = re.compile(r"\b(no|nope|not|wrong number)\b|n't\b", re.I)
_ITS_ME = re.compile(
    r"\b(yes|yeah|yep|yup|speaking|correct|(that's|it's|it is|that is) (me|right|correct)"
    r"|this is (he|she|him|her)|i am)\b",
    re.I,
)
# Anything else in the answer, such as "Yes, this is his wife", means asking again.
_HARMLESS = set(
    "yes yeah yep yup y speaking correct right that's that is it it's me i am i'm this oh um uh hi "
    "hello hey well please thanks thank you go ahead sure of course who who's calling what what's "
    "the and here sir ma'am vaani".split()
)
_AGAIN = re.compile(r"\b(again|repeat|pardon|sorry|what|slower|slowly|missed)\b", re.I)
_DONE = re.compile(r"\b(no|nope|thanks|thank you|got it|bye|goodbye|that's (all|it))\b", re.I)


def opening(first: str) -> str:
    return f"Hello, this is {NAME}, your AI assistant. Am I speaking with {first}?"


def opening_when_they_ring(first: str) -> str:
    return (
        f"Hello, this is {NAME}, your AI assistant. I have a message about your last request. "
        f"Am I speaking with {first}?"
    )


def news(message: str) -> str:
    """The result, without the greeting that has already been said."""
    hello = re.match(r"Hi ([^,.]+)[,.] ", message)
    if not hello:
        return f"Thank you. {message}"
    rest = message[hello.end() :]
    return f"Thank you, {hello[1]}. {rest[:1].upper()}{rest[1:]}"


class CallbackAgent:
    """No model decides who may hear the result. Only a plain yes does.

    `follow_up` makes the agent that asks what to change, when another call is possible.
    `told` and `refused` report how it went.
    """

    def __init__(
        self,
        name: str,
        message: str,
        told: Callable[[], None],
        refused: Callable[[], None] = lambda: None,
        follow_up: Callable[[], FollowUpAgent] | None = None,
    ):
        self._first = name.split()[0]
        self._names = set(re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", name.lower()))
        self._message = message
        self._on_told, self._on_refused = told, refused
        self._new_follow_up = follow_up
        self._talk: FollowUpAgent | None = None
        self._told = False
        self._tries = 0
        self._silences = 0

    @property
    def usage(self) -> Usage:
        return self._talk.usage if self._talk else Usage()

    def on_line(self, line: str | None, say: Say = say_nothing) -> AgentTurn:
        if self._talk:
            return self._talk.on_line(line, say)
        return self._after(line, say) if self._told else self._who_is_it(line, say)

    def interrupted(self, heard: str) -> None:
        if self._talk:
            self._talk.interrupted(heard)

    def time_up(self) -> str:
        return self._talk.time_up() if self._talk else "I have to go now. Goodbye."

    def _who_is_it(self, line: str | None, say: Say) -> AgentTurn:
        line = (line or "").replace("\u2019", "'")
        self._silences = 0 if line else self._silences + 1
        if _MACHINE.search(line) or self._silences > 1:
            words = f"This is {NAME}, an AI assistant, for {self._first}. Please call me back."
            return self._speak(f"{words} Once more. {words} Goodbye.", say, hang_up=True)
        if self._is_them(line):
            return self._tell(say)
        self._tries += 1
        if (_NO.search(line) and "?" not in line) or self._tries > 3:
            self._on_refused()
            return self._speak(
                f"No problem, sorry to bother you. Please ask {self._first} to call me back. "
                "Goodbye.",
                say,
                hang_up=True,
            )
        return self._speak(
            f"This is {NAME}, an AI assistant. I have a message that is only for {self._first}. "
            "Is that you?",
            say,
        )

    def _is_them(self, line: str) -> bool:
        line = line.lower()
        if _NO.search(line) or line.strip() in {"yes?", "yeah?"}:
            return False
        words = re.sub(r"\bthis is (he|she|him|her)\b", "it's me", line)
        if set(re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", words)) - _HARMLESS - self._names:
            return False
        # Voicemail can open with "this is Robin", so it only counts once we have asked again.
        named = rf"\b(this is|i'm|it's) {re.escape(self._first.lower())}\b"
        return bool(_ITS_ME.search(line) or (self._tries and re.search(named, line)))

    def _tell(self, say: Say) -> AgentTurn:
        self._told = True
        self._on_told()
        if self._new_follow_up:
            self._talk = self._new_follow_up()
            return self._speak(f"{news(self._message)} {self._talk.question}", say)
        return self._speak(f"{news(self._message)} Would you like me to say that again?", say)

    def _after(self, line: str | None, say: Say) -> AgentTurn:
        line = line or ""
        if not _DONE.search(line) and (_AGAIN.search(line) or clear_yes(line)):
            return self._tell(say)
        return self._speak(
            f"You're welcome, {self._first}. Have a lovely day. Goodbye.", say, hang_up=True
        )

    @staticmethod
    def _speak(words: str, say: Say, hang_up: bool = False) -> AgentTurn:
        say(words, must=True)
        return AgentTurn(speech=words, hang_up=hang_up)
