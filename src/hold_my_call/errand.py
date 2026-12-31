"""What every outgoing call shares: an agreed errand, and an agent that carries it out."""

import re
from abc import abstractmethod
from typing import Literal

from pydantic import BaseModel

from .brain import Brain
from .privacy import CANT_SHARE
from .tool_agent import AgentTurn, ToolAgent, tool

Outcome = Literal["cancelled", "kept", "needs_member", "booked", "not_booked", "dropped"]
CONSENT = "may I call you back"
NAME = "Vaani"  # what the assistant calls itself on every call


class Errand(BaseModel):
    """What the caller asked for, with the limits they set."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Who the call is for."""

    @property
    @abstractmethod
    def place(self) -> str:
        """Who we ring, such as "the gym"."""

    @abstractmethod
    def details(self) -> list[str]:
        """The request and its limits as sentences, for reading back."""

    @abstractmethod
    def shown(self) -> dict[str, str]:
        """The limits as the live page shows them."""

    @property
    def secret(self) -> str:
        """Digits the live page must hide."""
        return ""

    @property
    def private(self) -> str:
        """Words the live page must hide, such as why someone is seeing a doctor."""
        return ""

    def read_back(self, can_call_back: bool = True) -> str:
        if can_call_back:
            end = (
                "This is a demo, so I'll ring our own practice business, not a real one. "
                f"Then I'll call you back on this number. Is that right, and {CONSENT}?"
            )
        else:
            end = (
                "This is a demo, so I'll ring our own practice business, not a real one. "
                "I can only ring US numbers back, so you'll find the result on a web page. "
                "Is that right?"
            )
        return " ".join(["Let me check.", *self.details(), end])


PRESS_KEYS = tool(
    "press_keys",
    "Press keys on the phone menu.",
    {"digits": {"type": "string", "description": "Digits, * or #, such as 2"}},
)


class PressKeys(BaseModel):
    digits: str


class ErrandAgent(ToolAgent):
    """An agent on an outgoing call. It ends with an outcome the caller can be told."""

    tag = "rep"
    # The outcome once the agent holds proof, and when it had to give up.
    done: Outcome
    undone: Outcome

    def __init__(self, system: str, tools: list[dict], brain: Brain, request: Errand):
        super().__init__(system, tools, brain)
        self.request = request
        self.outcome: Outcome | None = None
        self.note = ""

    @property
    @abstractmethod
    def has_proof(self) -> bool: ...

    @property
    def in_doubt(self) -> bool:
        """Have we said yes to something they have not confirmed yet?"""
        return False

    @property
    def code(self) -> str:
        """The confirmation number or reference they gave."""
        return ""

    @abstractmethod
    def _too_much(self, words: str) -> str:
        """Why these words would share something private, or nothing."""

    def _keep_private(self, words: str, reason: str, no_to_offer: str = "") -> str:
        """Record the blocked words and return what to say instead.

        With an offer on the table they need a no to that, not "I can't share that".
        """
        instead = no_to_offer or CANT_SHARE
        self._check(False, f"Kept private. {reason}")
        self._note(f"Not spoken: {words!r}. {reason} You said instead: {instead!r}")
        return instead

    @property
    def can_retry(self) -> bool:
        """Is it certain that nothing was agreed, so that another call could not double it?"""
        return False

    @abstractmethod
    def callback(self) -> str:
        """What the caller hears when we ring back. Good news uses only checked facts."""

    def dropped(self) -> None:
        """The line closed. Settle the outcome if the agent had not finished."""
        self._settle("dropped", f"The call to {self.request.place} ended before it was confirmed.")

    def time_up(self) -> str:
        if self.outcome:
            return ""  # We have said goodbye already.
        words = self.goodbye
        outcome = "dropped" if self.in_doubt else self.undone
        self._settle(outcome, "The call took too long, so I ended it.")
        return words

    def failed(self) -> None:
        # They may have gone ahead after our last words, so do not claim that nothing happened.
        self._settle("dropped", "I had a technical problem and ended the call early.")

    def _settle(self, outcome: Outcome, note: str) -> None:
        if self.outcome is None:
            # With proof in hand it is done, however the call ended.
            self.outcome = self.done if self.has_proof else outcome
            self.note = note

    def _tool_press_keys(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        digits = PressKeys.model_validate(raw).digits
        if not digits or re.search(r"[^0-9*#]", digits):
            return False, "Only digits, * and # can be pressed."
        turn.keys = digits
        return True, "Pressed."
