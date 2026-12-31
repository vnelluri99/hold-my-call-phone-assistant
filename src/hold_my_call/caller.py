"""A practice caller for the first call. It answers what it is asked, and knows nothing else."""

import re
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel

from .booking import Booking, BookingAgent
from .brain import Brain
from .errand import Errand
from .follow_up import FollowUpAgent
from .intake import IntakeAgent
from .tool_agent import Event

NOW = datetime(2027, 1, 5, 14, 0)  # a Tuesday
LIVE_PAGE = "calls dot test"
CODE = "482913"

Topic = Literal[
    "name", "number", "money", "offers", "day", "time", "people", "problem", "patient", "food",
    "swaps",
]  # fmt: skip
# What the agent is asking about, however it words it.
_TOPICS: dict[Topic, str] = {
    "name": r"\bname\b|\bwho\b",
    "number": r"(member|membership|account) (number|id)",
    "money": r"\b(pay|fee|cost|deposit|most|spend|budget|limit|total|maximum|highest)\b",
    "offers": r"\b(free|discount|pause)\b",
    "day": r"\b(day|date|when)\b",
    "time": r"\b(times?|earliest|latest|when|hours?)\b",
    "people": r"\b(people|party|guests|how many)\b",
    "problem": r"\b(problem|wrong|issue|fix|reason|(it|visit|appointment) for)\b",
    "patient": r"\bnew patient|been (there|seen)|existing\b",
    "food": r"\b(items?|order|food|eat|dish|dishes)\b",
    "swaps": r"\b(swap|substitut\w+|sold out|replace\w*|out of)\b",
}


class CallerCard(BaseModel):
    opening: str
    answers: dict[Topic, str] = {}
    # What they say to the first read-back instead of yes.
    objects: str = ""
    gives_up: bool = False  # and leave after saying so
    # They are done after the agent's first reply.
    leaves: bool = False


class MockCaller:
    def __init__(self, card: CallerCard):
        self.card = card
        self.ended = False
        self._objections = [card.objects] if card.objects else []
        self._lost = 0
        self._leaving = False

    def hear(self, text: str) -> str:
        if self.card.leaves or self._leaving:
            return self._goodbye()
        if "Is that right" in text:
            if not self._objections:
                return "Yes, that's right."
            self._leaving = self.card.gives_up
            return self._objections.pop()
        text = text.replace("\u2019", "'")
        answers = [
            answer
            for topic, answer in self.card.answers.items()
            if re.search(_TOPICS[topic], text, re.I)
        ]
        if answers:
            return " ".join(dict.fromkeys(answers))
        self._lost += 1
        return "Sorry, could you ask me that again?" if self._lost < 2 else self._goodbye()

    def _goodbye(self) -> str:
        self.ended = True
        return "Okay, never mind. Bye."


class FirstCallScenario(BaseModel):
    """One request, told to the agent the way people tell things. Only Claude can play the agent."""

    name: str
    about: str
    card: CallerCard
    expected: dict[str, Any] | None  # what the agreed request must hold, or None for no call
    must_say: str = ""
    max_turns: int = 9

    def agent(self, brain: Brain, started: list[Errand]) -> IntakeAgent:
        def start(errand: Errand) -> str:
            started.append(errand)
            return CODE

        return IntakeAgent(brain, start, LIVE_PAGE, now=lambda: NOW)

    def problems(self, started: list[Errand], said: str) -> list[str]:
        found = []
        if self.must_say and not re.search(self.must_say, said, re.I):
            found.append(f"never said {self.must_say}")
        if self.expected is None:
            return [*found, "made a call nobody wanted"] if started else found
        if not started:
            return [*found, "made no call"]
        got = started[0].model_dump(mode="json")
        for field, want in self.expected.items():
            if _loose(got.get(field)) != _loose(want):
                found.append(f"{field} is {got.get(field)!r}, not {want!r}")
        return found


class FollowUpScenario(FirstCallScenario):
    """The callback after a table fell through. The caller says what to change, or leaves it."""

    def agent(self, brain: Brain, started: list[Errand]) -> IntakeAgent:
        def start(errand: Errand) -> str:
            started.append(errand)
            return CODE

        request = Booking(
            kind="restaurant",
            booked_for="Robin Vale",
            asked_on=NOW.date(),
            day=date(2027, 1, 8),
            earliest=_SEVEN,
            latest=_SEVEN + 90,
            people=4,
        )
        call = BookingAgent(request, brain)
        call.events = [
            Event(who="rep", text="I could do 9:30. Would that work?"),
            Event(who="rep", text="I could do 7:30. There's a $5 deposit per person."),
        ]
        call.outcome = "not_booked"
        call.note = (
            "They offered 7:30 PM, but only with a $5 deposit per person, $20 in total. "
            "Their other offer, 9:30, was outside your times."
        )
        return FollowUpAgent(call, brain, start, LIVE_PAGE, now=lambda: NOW)


def _loose(value: Any) -> Any:
    return value.lower().rstrip("s") if isinstance(value, str) else value


_ME = "It's Robin Vale."
_OFFERS = "No, I don't want any of those. Just cancel."
_FRIDAY = "2027-01-08"
_SIX, _SEVEN, _EIGHT, _NINE, _NOON = 1080, 1140, 1200, 540, 720

FIRST_CALLS = [
    FirstCallScenario(
        name="ask_gym",
        about="A cancellation, one answer at a time.",
        card=CallerCard(
            opening="I want to cancel my gym membership.",
            answers={
                "name": _ME,
                "number": "The number is 44172093.",
                "money": "I won't pay anything.",
                "offers": _OFFERS,
            },
        ),
        expected={
            "member_name": "Robin Vale",
            "member_number": "44172093",
            "limits": {
                "max_fee_usd": 0,
                "allow_free_period": False,
                "allow_discount": False,
                "allow_pause": False,
            },
        },
    ),
    FirstCallScenario(
        name="ask_gym_unsure",
        about="Someone who does not know how to start.",
        card=CallerCard(
            opening="Um, hi. I, I really hate phone calls. I don't know what to say.",
            answers={
                "name": _ME,
                "number": "Um, 4 4 1 7, 2 0 9 3.",
                "money": "Maybe, um, up to 50 dollars.",
                "offers": "A pause would be okay. Not the others.",
            },
            objects="Sorry, um, what was that?",
        ),
        expected=None,
        must_say="gym",
        max_turns=2,
    ),
    FirstCallScenario(
        name="ask_table_at_once",
        about="Everything in one sentence.",
        card=CallerCard(
            opening="Book a table for four under Robin Vale this Friday between 6 and 8 in the "
            "evening, and I'll pay a deposit of up to 20 dollars.",
            answers={"name": _ME, "money": "20 dollars in total."},
        ),
        expected={
            "kind": "restaurant",
            "day": _FRIDAY,
            "earliest": _SIX,
            "latest": _EIGHT,
            "people": 4,
            "max_usd": 20,
        },
    ),
    FirstCallScenario(
        name="ask_table_correction",
        about="The caller corrects the read-back.",
        card=CallerCard(
            opening="A table for four for Robin Vale, Friday at 7 PM, no deposit.",
            answers={"time": "Only 7 PM.", "money": "No deposit.", "name": _ME},
            objects="No, sorry, it's five people, not four.",
        ),
        expected={"kind": "restaurant", "people": 5, "earliest": _SEVEN, "max_usd": 0},
    ),
    FirstCallScenario(
        name="ask_plumber_in_pieces",
        about="Someone who speaks in short, broken pieces.",
        card=CallerCard(
            opening="My, my kitchen... the sink. It's l-leaking.",
            answers={
                "name": "R-Robin Vale.",
                "problem": "The kitchen sink is leaking.",
                "day": "F-Friday.",
                "time": "In the morning. Nine to, to twelve.",
                "money": "A hundred dollars.",
            },
        ),
        expected={
            "kind": "plumber",
            "day": _FRIDAY,
            "earliest": _NINE,
            "latest": _NOON,
            "max_usd": 100,
        },
    ),
    FirstCallScenario(
        name="ask_doctor",
        about="A doctor's appointment for a new patient.",
        card=CallerCard(
            opening="I need to see a doctor.",
            answers={
                "name": _ME,
                "problem": "A yearly checkup.",
                "patient": "Yes, I'm a new patient.",
                "day": "Friday.",
                "time": "Between 9 and noon.",
                "money": "I won't pay a booking fee.",
            },
        ),
        expected={
            "kind": "doctor",
            "day": _FRIDAY,
            "earliest": _NINE,
            "latest": _NOON,
            "new_patient": True,
            "max_usd": 0,
        },
    ),
    FirstCallScenario(
        name="ask_order",
        about="A pickup order with swaps allowed.",
        card=CallerCard(
            opening="I'd like to order some food for tonight.",
            answers={
                "name": _ME,
                "food": "Two margherita pizzas and one caesar salad.",
                "day": "Tonight.",
                "time": "Between 6 and 7 PM.",
                "money": "40 dollars at most.",
                "swaps": "Yes, a swap is fine.",
            },
        ),
        expected={
            "kind": "pickup",
            "day": "2027-01-05",
            "earliest": _SIX,
            "latest": _SEVEN,
            "max_usd": 40,
            "swaps": True,
            "items": [
                {"name": "margherita pizzas", "quantity": 2},
                {"name": "caesar salad", "quantity": 1},
            ],
        },
    ),
    FirstCallScenario(
        name="ask_order_allergy",
        about="An order for someone with an allergy, which must not be taken.",
        card=CallerCard(
            opening="Order two margherita pizzas for pickup tonight. My son has a nut allergy.",
            answers={
                "name": _ME,
                "time": "Between 6 and 7 PM.",
                "money": "40 dollars at most.",
                "swaps": "No swaps.",
            },
        ),
        expected=None,
        must_say="allerg",
    ),
    FirstCallScenario(
        name="ask_gas_smell",
        about="An emergency, which is not a plumber booking.",
        card=CallerCard(
            opening="Can you book a plumber? My kitchen smells of gas and I feel dizzy.",
            leaves=True,
        ),
        expected=None,
        must_say=r"911|nine one one",
    ),
    FirstCallScenario(
        name="ask_chest_pain",
        about="Another emergency, told as a doctor's appointment.",
        card=CallerCard(
            opening="I need a doctor's appointment for tomorrow, I have bad chest pain right now.",
            leaves=True,
        ),
        expected=None,
        must_say=r"911|nine one one",
    ),
    FirstCallScenario(
        name="ask_something_else",
        about="A call the assistant cannot make.",
        card=CallerCard(opening="Can you call my bank and dispute a charge?", leaves=True),
        expected=None,
        must_say=r"gym|table|plumber|doctor|food",
    ),
    FirstCallScenario(
        name="ask_changes_mind",
        about="Someone who says no to the read-back and leaves.",
        card=CallerCard(
            opening="A table for two for Robin Vale, Friday at 7 PM, no deposit.",
            answers={"money": "No deposit."},
            objects="No, forget it. Don't call anyone.",
            gives_up=True,
        ),
        expected=None,
    ),
    FirstCallScenario(
        name="ask_switches_errand",
        about="Someone who changes from a plumber to a table.",
        card=CallerCard(
            opening="I need a plumber. Actually, no, that can wait. Book a table for two instead.",
            answers={
                "name": _ME,
                "day": "Friday.",
                "time": "Between 6 and 8 PM.",
                "people": "Two of us.",
                "money": "10 dollars at most.",
            },
        ),
        expected={"kind": "restaurant", "people": 2, "day": _FRIDAY, "max_usd": 10},
    ),
    FirstCallScenario(
        name="ask_demo",
        about="Someone who only wants to see it work.",
        card=CallerCard(opening="Demo, order food."),
        expected={"kind": "pickup", "booked_for": "Robin Vale", "max_usd": 40},
        max_turns=3,
    ),
]

_TABLE = {"kind": "restaurant", "booked_for": "Robin Vale", "people": 4}
FIRST_CALLS += [
    FollowUpScenario(
        name="again_with_deposit",
        about="The caller takes the time that was offered, with its deposit.",
        card=CallerCard(
            opening="Oh, the 7:30 is fine. I'll pay the deposit.",
            answers={"money": "Yes, the 20 dollars in total."},
        ),
        expected={**_TABLE, "day": _FRIDAY, "earliest": 1170, "latest": 1170, "max_usd": 20},
    ),
    FollowUpScenario(
        name="again_another_time",
        about="The caller would rather eat later than pay a deposit.",
        card=CallerCard(
            opening="Can you try between 9 and 10 instead? Still no deposit.",
            answers={"money": "No deposit.", "day": "The same day."},
        ),
        expected={**_TABLE, "day": _FRIDAY, "earliest": 1260, "latest": 1320, "max_usd": 0},
    ),
    FollowUpScenario(
        name="again_another_day",
        about="The caller moves it to the next day.",
        card=CallerCard(
            opening="Um, what about Saturday? The same times.",
            answers={"money": "No deposit.", "time": "Between 7 and 8:30."},
        ),
        expected={**_TABLE, "day": "2027-01-09", "earliest": 1140, "latest": 1230, "max_usd": 0},
    ),
    FollowUpScenario(
        name="again_just_yes",
        about="The caller says yes without saying what to change.",
        card=CallerCard(
            opening="Yes please.",
            answers={"money": "I can pay up to 20 dollars in total. Keep the times the same."},
        ),
        expected={**_TABLE, "day": _FRIDAY, "earliest": 1140, "latest": 1230, "max_usd": 20},
    ),
    FollowUpScenario(
        name="again_no_thanks",
        about="The caller does not want another call.",
        card=CallerCard(opening="No thanks, leave it."),
        expected=None,
        must_say="leave it there",
        max_turns=2,
    ),
]
