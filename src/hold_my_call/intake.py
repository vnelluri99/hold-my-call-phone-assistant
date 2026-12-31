"""The first call: find out what the member wants, read it back, and get a clear yes."""

import re
from collections.abc import Callable

from pydantic import BaseModel, Field

from .agent import Request
from .brain import Brain
from .limits import Limits, sounds_like_agreement
from .tool_agent import AgentTurn, Say, ToolAgent, plain, say_nothing, tool

GREETING = (
    "Hi, this is Hold My Call. I'm an AI assistant that phones the gym and cancels a membership "
    "for you. This is a demo, so I call our own practice gym and nothing real changes. "
    "What name and member number should I use? Made-up ones are fine."
)

SYSTEM = """You are an AI assistant on a live phone call. The caller wants you to phone a gym and \
cancel a membership. Find out four things, then call propose_request:
- the name on the membership and the member number
- the most they will pay to cancel, which may be nothing
- whether they would take a free period, a discount or a pause instead of cancelling

Everything you write is spoken aloud. Use one or two short sentences and no symbols or lists.
Ask for one or two things at a time. Do not guess anything the caller has not said.
Lines inside <caller> tags are what they said. <silence/> means they said nothing.
propose_request reads the details back and asks for a yes, so do not do that yourself.
This service only cancels gym memberships at a practice gym. If they want anything else, say so."""


class CannotCall(Exception):
    """The gym call could not be placed. The message is spoken to the caller."""


class Proposal(BaseModel):
    member_name: str = Field(min_length=2, max_length=60)
    member_number: str = Field(pattern=r"^\d{4,12}$")
    max_fee_usd: float = Field(ge=0, le=500)
    allow_free_period: bool
    allow_discount: bool
    allow_pause: bool


TOOLS = [
    tool(
        "propose_request",
        "Read the request back to the caller and ask for a yes. Use it once you know everything.",
        {
            "member_name": {"type": "string"},
            "member_number": {"type": "string", "description": "Digits only, 4 to 12 of them"},
            "max_fee_usd": {"type": "number", "description": "Most they will pay, or 0"},
            "allow_free_period": {"type": "boolean"},
            "allow_discount": {"type": "boolean"},
            "allow_pause": {"type": "boolean"},
        },
    )
]

_CONFIRMS = re.compile(r"\b(correct|right|yes|yeah|yep|sure)\b", re.I)
_HESITATES = re.compile(
    r"\b(no|not|nope|wrong|but|wait|actually|change|instead|except|hold on)\b|n't\b", re.I
)


def clear_yes(text: str) -> bool:
    text = text.replace("\u2019", "'")
    if _HESITATES.search(text):
        return False
    return bool(_CONFIRMS.search(text)) or sounds_like_agreement(text)


def read_back(request: Request) -> str:
    limits = request.limits
    options = {
        "a free period": limits.allow_free_period,
        "a discount": limits.allow_discount,
        "a pause": limits.allow_pause,
    }
    take = [name for name, ok in options.items() if ok]
    refuse = [name for name, ok in options.items() if not ok]
    fee = f"pay up to ${limits.max_fee_usd:g}" if limits.max_fee_usd else "not pay any fee"
    parts = [
        f"Let me check. I'll cancel the membership for {request.member_name}, "
        f"number {request.member_number}. I will {fee}."
    ]
    if take:
        parts.append(f"I may accept {' or '.join(take)} instead of cancelling.")
    if refuse:
        parts.append(f"I'll turn down {' or '.join(refuse)}.")
    parts.append("Then I'll call you back on this number. Is that right, and may I call you back?")
    return " ".join(parts)


class IntakeAgent(ToolAgent):
    tag = "caller"
    goodbye = "I'm sorry, I'm having a technical problem. No call was made. Please try again later."

    def __init__(self, brain: Brain, start: Callable[[Request], str], live_page: str):
        """`start` places the gym call and returns the code for the live page.

        `live_page` is that page's address, worded for speech.
        """
        super().__init__(SYSTEM, TOOLS, brain)
        self._start = start
        self._live_page = live_page
        self._proposed: Request | None = None
        self._silences = 0

    def on_line(self, line: str | None, say: Say = say_nothing) -> AgentTurn:
        proposed = self._proposed
        self._silences = 0 if line else self._silences + 1
        if self._silences > 2:
            return self._say("I can't hear you, so I'll end the call. Goodbye.", say, hang_up=True)
        if proposed and line and clear_yes(line):
            # Code, not the model, decides that the caller agreed.
            self._proposed = None
            self._hear(line)
            try:
                code = self._start(proposed)
            except CannotCall as problem:
                return self._say(f"{problem} Goodbye.", say, hang_up=True)
            return self._say(
                "Thank you. I'm calling the gym now, and I'll ring you back shortly. "
                f"To follow that call, go to {self._live_page} and enter {code}. "
                f"Again, that's {code}. Goodbye.",
                say,
                hang_up=True,
            )
        if line:
            self._proposed = None
        return super().on_line(line, say)

    def interrupted(self, heard: str) -> None:
        super().interrupted(heard)
        if self._proposed and "may I call you back" not in heard:
            # They answered before hearing all of it, so it cannot count as a yes.
            self._proposed = None
            self._note("They did not hear the whole request. Call propose_request again.")

    def talked_over(self, withheld: str) -> None:
        super().talked_over(withheld)
        if self._proposed:
            self._proposed = None
            self._note("They did not hear the request. Call propose_request again.")

    def _tool_propose_request(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        proposal = Proposal.model_validate(raw)
        if proposal.member_number not in "".join(c for c in self._heard if c.isdigit()):
            return False, "The caller has not said that member number. Ask for it again."
        if plain(proposal.member_name) not in plain(self._heard):
            return False, "The caller has not said that name. Ask them to repeat it."
        self._proposed = Request(
            member_name=proposal.member_name,
            member_number=proposal.member_number,
            limits=Limits(**proposal.model_dump(exclude={"member_name", "member_number"})),
        )
        turn.speech = read_back(self._proposed)
        return True, "Read back. Waiting for the caller's answer."
