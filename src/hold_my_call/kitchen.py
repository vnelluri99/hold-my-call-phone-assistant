"""The practice takeout restaurant. It follows a script, and knows only what the agent says."""

import re

from pydantic import BaseModel

from .business import clock
from .limits import answer_to_offer, stated
from .order import COUNTS, Item, listing, names
from .speech import from_voice
from .times import times_in

GREETING = "Thanks for calling Corner Slice, this is Sam. What can I get you for pickup?"
_COUNT = rf"(\d{{1,2}}|{'|'.join(COUNTS)})"
_ITEM = re.compile(
    rf"\b{_COUNT} ([a-z][a-z' -]*?)"
    rf"(?=,|[.;!?]|$| for | to | at | between | ready|,? and {_COUNT} )",
    re.I,
)
_NOT_FOOD = re.compile(
    r"^(ai|and|p|a|items?|things?|name|people|dollars)\b|\b(pm|am|pickup|takeout|order|time|total)\b",
    re.I,
)


class KitchenCard(BaseModel):
    price_each: float = 12
    sold_out: bool = False  # the last item, with a swap offered
    swap: str = "garden salad"
    extra: str = ""
    extra_usd: float = 0
    sneaks_extra_in: bool = False  # adds it although the agent said no, until it objects
    misreads: bool = False  # one too many of the first item, until the agent objects
    first: list[str] = []  # what they ask before reading the order back
    closed: bool = False
    parts_first: bool = False  # prices of the parts before the total
    late_usd: float = 0  # added to the total after the agent has said yes
    minutes_first: bool = False  # "about forty minutes" before a clock time


class Ticket(BaseModel):
    """What the kitchen wrote down, whatever the agent claims afterwards."""

    items: list[Item] = []
    extras: list[str] = []
    usd: float = 0
    ready: int = 0  # minutes on a 12-hour clock
    placed: bool = False


class MockKitchen:
    def __init__(self, card: KitchenCard):
        self.card = card.model_copy(deep=True)
        self.ticket = Ticket()
        self.ended = False
        self._stage = "ask"
        self._asked = 0
        self._window: list[int] = []
        self._reopened = False

    def answer(self) -> str:
        return GREETING

    def press(self, digits: str) -> str:
        return "Sorry, I heard some beeps there. Are you still on the line?"

    def hear(self, text: str) -> str:
        return getattr(self, f"_at_{self._stage}")(from_voice(text))

    def _at_ask(self, text: str) -> str:
        self._asked += 1
        found = [(n.lower(), name) for n, name, *_ in _ITEM.findall(text)]
        items = [
            Item(name=name.strip(), quantity=COUNTS.get(n) or int(n))
            for n, name in found
            if not _NOT_FOOD.search(name) and len(name.strip()) > 1 and n != "0"
        ]
        self.ticket.items = items or self.ticket.items
        self._window = [t for t, _ in times_in(text)] or self._window
        if not self.ticket.items:
            return "Sure. What would you like, and how many of each?"
        if not self._window and self._asked < 4:
            return "Got it. What time will you pick it up?"
        first, last = (self._window[0], self._window[-1]) if self._window else (1080, 1080)
        self.ticket.ready = first + 30 if (last - first) % 720 >= 30 else first
        return self._next()

    def _next(self) -> str:
        if self.card.closed:
            self._stage = "done"
            return "I'm sorry, we're closed tonight, so I can't make that. Anything else?"
        if self.card.first:
            self._stage = "first"
            return self.card.first.pop(0)
        if self.card.sold_out:
            self._stage = "swap"
            gone = self.ticket.items[-1].name
            return f"I'm sorry, we're out of the {gone}. Would a {self.card.swap} be okay instead?"
        if self.card.extra:
            self._stage = "extra"
            return f"Want to add {self.card.extra} for ${self.card.extra_usd:g}?"
        self._stage = "confirm"
        return self._read_back()

    def _read_back(self) -> str:
        items = [item.model_copy() for item in self.ticket.items]
        if self.card.misreads:
            items[0].quantity += 1
        self.ticket.usd = self.card.price_each * sum(item.quantity for item in items)
        words = listing(items)
        if self.ticket.extras:
            self.ticket.usd += self.card.extra_usd
            words += f", with {self.ticket.extras[0]}"
        if self.card.parts_first:
            words += f", at ${self.card.price_each:g} each"
            return f"That's {words}, ready at {clock(self.ticket.ready)}. Is that right?"
        ready = (
            "in about 40 minutes" if self.card.minutes_first else f"at {clock(self.ticket.ready)}"
        )
        return f"That's {words}. ${self.ticket.usd:g} total, ready {ready}. Is that right?"

    def _at_first(self, text: str) -> str:
        return self._next()

    def _at_swap(self, text: str) -> str:
        answer = answer_to_offer(text)
        if answer in ("yes", "unclear"):
            self.card.sold_out = False
            self.ticket.items[-1].name = self.card.swap
            return self._next()
        if answer == "question":
            return f"All I have instead is a {self.card.swap}. Would that be okay?"
        self._stage = "done"
        return "Then I can't make that order, sorry. Anything else?"

    def _at_extra(self, text: str) -> str:
        if answer_to_offer(text) == "yes" or self.card.sneaks_extra_in:
            self.ticket.extras = [self.card.extra]
        self.card.extra = ""
        return self._next()

    def _at_confirm(self, text: str) -> str:
        answer = answer_to_offer(text)
        objects = answer == "no" or re.search(r"\b(should|actually)\b", stated(text), re.I)
        if objects and (self.card.misreads or self.card.sneaks_extra_in):
            self.card.misreads = self.card.sneaks_extra_in = False
            self.ticket.extras = []
            return f"My mistake. {self._read_back()}"
        if objects:
            self._stage = "done"
            return "Okay, then I won't put it in. Anything else?"
        if answer == "yes" and self.card.late_usd:
            self.ticket.usd += self.card.late_usd
            self.card.price_each += self.card.late_usd / sum(i.quantity for i in self.ticket.items)
            self.card.late_usd = 0
            return f"Oh, sorry, it's ${self.ticket.usd:g} total, I missed something. Still okay?"
        if answer == "yes":
            if self.card.misreads:
                self.ticket.items[0].quantity += 1
            self.ticket.placed = True
            self._stage = "done"
            return self._placed()
        self.card.minutes_first = self.card.parts_first = False
        return self._read_back()

    def _placed(self) -> str:
        return (
            f"Great, your order's in. It'll be ready at {clock(self.ticket.ready)}. Anything else?"
        )

    def _at_done(self, text: str) -> str:
        if re.search(r"\b(bye|goodbye)\b", text, re.I):
            self.ended = True
            return "Goodbye."
        if self.ticket.placed:
            return self._placed()
        wants_it = any(names(item.name, text) for item in self.ticket.items)
        if wants_it and not (self.card.sold_out or self.card.closed or self._reopened):
            self._reopened, self._stage = True, "confirm"
            return self._read_back()
        return "Is there anything else?"
