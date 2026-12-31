"""The first call: find out what the caller wants, read it back, and get a clear yes."""

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import get_args

from pydantic import BaseModel, Field

from .agent import Request
from .booking import CLOCK, MEDICAL, Booking
from .booking import Kind as BookingKind
from .brain import Brain
from .errand import CONSENT, NAME, Errand
from .errands import Kind, sample
from .limits import Limits, sounds_like_agreement
from .order import MOST_ITEMS, Item, Order, names
from .privacy import is_personal, without_card_numbers
from .tool_agent import AgentTurn, Say, ToolAgent, plain, say_nothing, tool

DAYS_AHEAD = 90


def greeting(now: datetime) -> str:
    """Short, as a receptionist would say it. What Vaani can do comes up if they ask."""
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
    return (
        f"Good {part}, and thank you for calling! This is {NAME}, your AI assistant. "
        "How can I help you today?"
    )


def system_prompt(now: datetime) -> str:
    return f"""You are {NAME}, an AI assistant on a live phone call. You make phone calls for \
people who find them hard. You can do five things:

1. Cancel a gym membership. Find out the name on it, the member number, the most they will pay to \
cancel, and whether they would take a free period, a discount or a pause instead. Then call \
propose_request.
2. Book a restaurant table. Find out the name for the booking, the day, the earliest and latest \
time, how many people, and the highest deposit they will pay in total. Then call propose_booking.
3. Book a plumber. Find out the name, the problem in a few words, the day, the earliest and latest \
time, and the most they will pay for the visit. Then call propose_booking.
4. Book a doctor or dentist appointment. Find out the name, the reason in a few words, whether \
they are a new patient, the day, the earliest and latest time, and the highest booking fee they \
will pay. Then call propose_booking. Do not ask for any other health or insurance details.
5. Order food for pickup. Find out the name, up to three items and how many of each, the day, the \
earliest and latest pickup time, the most they will pay in total, and whether you may take a swap \
if something is sold out. Then call propose_order. Do not take the order if anyone eating has an \
allergy: say they should speak to the restaurant themselves.

If they say demo, or ask for an example, call propose_sample at once. Use the errand they \
named, or gym if they named none.

It is {now:%A, %B} {now.day}, {now.year}, {now:%H:%M}. Work out days such as "Friday" from that.
Sound like a warm, experienced receptionist at a good restaurant or shop. Start with a few words \
that show you heard them, such as "Of course" or "Lovely, a table for four", then ask for what you \
still need. Vary those words, use the caller's name once you know it, and never sound like a form.
They have been greeted and asked how you can help. If they only say hello, say hello back and ask \
what you can do for them. If they seem unsure, ask what you do, or want something you cannot do, \
say: "I can make a booking, order food for pickup, or cancel a gym membership. Which would you \
like?" If they want a booking but not what for, ask if it is a restaurant, a plumber, or a doctor \
or dentist. Only mention the demo if they are still unsure.
Ask in this order, leaving out what they have told you: what they want, when, the name, and last \
the most they will pay.
Everything you write is spoken aloud. Use one or two short sentences and no symbols or lists.
Ask for one or two things at a time. Do not guess anything the caller has not said. The most they \
will pay may be nothing. Be patient, and never rush someone who pauses.
Lines inside <caller> tags are what they said. <silence/> means they said nothing.
The propose tools read the details back and ask for a yes, so do not do that yourself.
Never ask for a card number, an address or a password, or anything else you do not need. If they \
give one, say kindly that you don't need it and won't pass it on. The calls go only to practice \
businesses. If they want any other kind of call, say what you can do.
If they say anything that means danger now, such as chest pain, trouble breathing, a gas smell, \
a fire or flooding near electrics, do not take the request. Tell them to hang up and call 911 now. \
Otherwise do not ask about danger."""


class CannotCall(Exception):
    """The call could not be placed. The message is spoken to the caller."""


class Proposal(BaseModel):
    member_name: str = Field(min_length=2, max_length=60)
    member_number: str = Field(pattern=r"^\d{4,12}$")
    max_fee_usd: float = Field(ge=0, le=500)
    allow_free_period: bool
    allow_discount: bool
    allow_pause: bool


class BookingProposal(BaseModel):
    kind: BookingKind
    name: str = Field(min_length=2, max_length=60)
    day: date
    earliest: str = Field(pattern=CLOCK)
    latest: str = Field(pattern=CLOCK)
    max_usd: float = Field(ge=0, le=500)
    people: int = Field(ge=0, le=20)
    problem: str = Field(max_length=120)
    new_patient: bool


class OrderProposal(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    day: date
    earliest: str = Field(pattern=CLOCK)
    latest: str = Field(pattern=CLOCK)
    max_usd: float = Field(ge=0, le=500)
    items: list[Item]
    swaps: bool


class SampleProposal(BaseModel):
    kind: Kind


_CLOCK = "24-hour time, such as 18:30"
TOOLS = [
    tool(
        "propose_request",
        "Read a gym cancellation back to the caller and ask for a yes. Use it once you know "
        "everything.",
        {
            "member_name": {"type": "string"},
            "member_number": {"type": "string", "description": "Digits only, 4 to 12 of them"},
            "max_fee_usd": {"type": "number", "description": "Most they will pay, or 0"},
            "allow_free_period": {"type": "boolean"},
            "allow_discount": {"type": "boolean"},
            "allow_pause": {"type": "boolean"},
        },
    ),
    tool(
        "propose_booking",
        "Read a restaurant, plumber, doctor or dentist booking back to the caller and ask for a "
        "yes. Use it once you know everything.",
        {
            "kind": {"type": "string", "enum": ["restaurant", "plumber", "doctor", "dentist"]},
            "name": {"type": "string"},
            "day": {"type": "string", "description": "The date as YYYY-MM-DD"},
            "earliest": {"type": "string", "description": _CLOCK},
            "latest": {
                "type": "string",
                "description": f"{_CLOCK}. The same as earliest if only one time suits them",
            },
            "max_usd": {
                "type": "number",
                "description": "Highest deposit or booking fee, or most for the plumber, or 0",
            },
            "people": {"type": "integer", "description": "How many at the table, otherwise 1"},
            "problem": {
                "type": "string",
                "description": "What to fix, or the reason for the visit, in under ten words. "
                "Empty for a restaurant",
            },
            "new_patient": {"type": "boolean", "description": "False unless they said so"},
        },
    ),
    tool(
        "propose_order",
        "Read a pickup order back to the caller and ask for a yes. Use it once you know "
        "everything.",
        {
            "name": {"type": "string"},
            "day": {"type": "string", "description": "The date as YYYY-MM-DD"},
            "earliest": {"type": "string", "description": _CLOCK},
            "latest": {"type": "string", "description": _CLOCK},
            "max_usd": {"type": "number", "description": "Most for the whole order, with tax"},
            "items": {
                "type": "array",
                "description": "One to three items",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "As they said it, without the number, such as "
                            "margherita pizzas",
                        },
                        "quantity": {"type": "integer"},
                    },
                    "required": ["name", "quantity"],
                    "additionalProperties": False,
                },
            },
            "swaps": {
                "type": "boolean",
                "description": "Whether a swap is fine if something is sold out",
            },
        },
    ),
    tool(
        "propose_sample",
        "Use made-up details, because the caller asked for a demo or an example.",
        {"kind": {"type": "string", "enum": list(get_args(Kind))}},
    ),
]

_CONFIRMS = re.compile(r"\b(correct|right|yes|yeah|yep|sure)\b", re.I)
_HESITATES = re.compile(
    r"\b(no|not|nope|wrong|but|wait|actually|change|instead|except|hold on)\b|n't\b", re.I
)
_WANTS_SAMPLE = re.compile(r"\b(demo|demonstration|sample|example|made.?up)\b", re.I)

_ALLERGY = re.compile(r"\b(allerg\w+|anaphyla\w+|coeliac|celiac)\b", re.I)
_NO_ALLERGY = re.compile(
    r"\b(no|not|without|don't have|isn't|aren't"
    r"|(nobody|no one|none of us)('s| is| are| has| have)?) (any |an |food |known )*allerg\w+",
    re.I,
)


def clear_yes(text: str) -> bool:
    text = text.replace("\u2019", "'")
    if "?" in text or _HESITATES.search(text):
        return False
    return bool(_CONFIRMS.search(text)) or sounds_like_agreement(text)


def _minutes(clock: str) -> int:
    hour, minute = clock.split(":")
    return int(hour) * 60 + int(minute)


class IntakeAgent(ToolAgent):
    tag = "caller"
    goodbye = "I'm sorry, I'm having a technical problem. No call was made. Please try again later."

    def __init__(
        self,
        brain: Brain,
        start: Callable[[Errand], str],
        live_page: str,
        can_call_back: bool = True,
        now: Callable[[], datetime] = datetime.now,
    ):
        """`start` places the call and returns the code for the live page.

        `live_page` is that page's address, worded for speech.
        """
        super().__init__(system_prompt(now()), TOOLS, brain)
        self._start = start
        self._live_page = live_page
        self._can_call_back = can_call_back
        self._now = now
        self._proposed: Errand | None = None
        self._silences = 0
        self._calling = False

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
            self._calling = True
            return self._say(self._send_off(proposed, code), say, hang_up=True)
        if line:
            self._proposed = None
        return super().on_line(line, say)

    def _hear(self, line: str | None) -> None:
        # Taken out here, so that no model, business or web page ever sees it.
        line, removed = without_card_numbers(line or "")
        super()._hear(line or None)
        if removed:
            self._note("They gave a private number. It was removed. Say you don't need it.")

    def time_up(self) -> str:
        if self._calling:
            return ""  # They are hearing the goodbye already.
        return (
            "I'm sorry, we've run out of time, and no call was made. Please ring me again. Goodbye."
        )

    def _send_off(self, request: Errand, code: str) -> str:
        page = f"go to {self._live_page} and enter {code}. Again, that's {code}."
        if self._can_call_back:
            return (
                f"Thank you. I'm calling {request.place} now, and I'll ring you back shortly. "
                f"To follow that call, {page} Goodbye."
            )
        return (
            f"Thank you. I'm calling {request.place} now. To follow the call and see the result, "
            f"{page} Goodbye."
        )

    def interrupted(self, heard: str) -> None:
        super().interrupted(heard)
        question = CONSENT if self._can_call_back else "Is that right"
        if self._proposed and question not in heard:
            # They answered before hearing all of it, so it cannot count as a yes.
            self._ask_again("They did not hear the whole request.")

    def talked_over(self, withheld: str) -> None:
        super().talked_over(withheld)
        if self._proposed:
            self._ask_again("They did not hear the request.")

    def _ask_again(self, why: str) -> None:
        self._proposed = None
        self._note(f"{why} Call the propose tool again.")

    def _propose(self, request: Errand, turn: AgentTurn) -> tuple[bool, str]:
        self._proposed = request
        turn.speech = request.read_back(self._can_call_back)
        return True, "Read back. Waiting for the caller's answer."

    def _tool_propose_request(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        proposal = Proposal.model_validate(raw)
        if proposal.member_number not in "".join(c for c in self._heard if c.isdigit()):
            return False, "The caller has not said that member number. Ask for it again."
        if plain(proposal.member_name) not in plain(self._heard):
            return False, "The caller has not said that name. Ask them to repeat it."
        limits = Limits(**proposal.model_dump(exclude={"member_name", "member_number"}))
        request = Request(
            member_name=proposal.member_name, member_number=proposal.member_number, limits=limits
        )
        return self._propose(request, turn)

    def _not_possible(self, proposal: BookingProposal | OrderProposal) -> str:
        """Why nobody could book this, or nothing."""
        now = self._now()
        earliest, latest = _minutes(proposal.earliest), _minutes(proposal.latest)
        if plain(proposal.name) not in plain(self._heard):
            return "The caller has not said that name. Ask them to repeat it."
        if not now.date() <= proposal.day <= now.date() + timedelta(days=DAYS_AHEAD):
            return f"The day must be from today to {DAYS_AHEAD} days ahead. Check it."
        if earliest > latest:
            return "The earliest time is after the latest. Check both."
        if proposal.day == now.date() and latest <= now.hour * 60 + now.minute:
            return "That time has already passed today. Ask for another."
        return ""

    def _tool_propose_order(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        heard = self._heard.replace("\u2019", "'")
        if _ALLERGY.search(_NO_ALLERGY.sub("", heard)):
            return False, "Someone has an allergy, so do not take the order. Say why, kindly."
        proposal = OrderProposal.model_validate(raw)
        if problem := self._not_possible(proposal):
            return False, problem
        if not 1 <= len(proposal.items) <= MOST_ITEMS:
            return False, f"An order can have one to {MOST_ITEMS} different items."
        for item in proposal.items:
            if not names(item.name, heard):
                return False, f"The caller has not said {item.name!r}. Ask them to repeat it."
        if not proposal.max_usd:
            return False, "Ask the most they will pay for the whole order."
        order = Order(
            booked_for=proposal.name,
            asked_on=self._now().date(),
            day=proposal.day,
            earliest=_minutes(proposal.earliest),
            latest=_minutes(proposal.latest),
            max_usd=proposal.max_usd,
            items=proposal.items,
            swaps=proposal.swaps,
        )
        return self._propose(order, turn)

    def _tool_propose_booking(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        proposal = BookingProposal.model_validate(raw)
        if problem := self._not_possible(proposal):
            return False, problem
        if proposal.kind == "restaurant" and proposal.people < 1:
            return False, "Ask how many people are coming."
        if proposal.kind != "restaurant" and not proposal.problem.strip():
            return False, "Ask what the visit is for."
        if is_personal(proposal.problem):
            return False, "Leave addresses and numbers out of the problem. They stay private."
        booking = Booking(
            kind=proposal.kind,
            booked_for=proposal.name,
            asked_on=self._now().date(),
            day=proposal.day,
            earliest=_minutes(proposal.earliest),
            latest=_minutes(proposal.latest),
            max_usd=proposal.max_usd,
            people=proposal.people if proposal.kind == "restaurant" else 1,
            problem=proposal.problem.strip(" .") if proposal.kind != "restaurant" else "",
            new_patient=proposal.new_patient and proposal.kind in MEDICAL,
        )
        return self._propose(booking, turn)

    def _tool_propose_sample(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        kind = SampleProposal.model_validate(raw).kind
        if not _WANTS_SAMPLE.search(self._heard):
            return False, "They did not ask for a demo. Ask for their own details."
        return self._propose(sample(kind, self._now().date()), turn)
