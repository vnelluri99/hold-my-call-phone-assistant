"""Ordering food for pickup: the right items, a total and a time that the caller allowed."""

import re
from typing import Literal

from pydantic import BaseModel, Field

from .booking import TOOLS, Booking, BookingAgent, Price
from .limits import Verdict, amounts_in
from .times import spoken
from .tool_agent import AgentTurn, tool

MOST_ITEMS = 3
_WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
COUNTS = {"a": 1, "an": 1} | {word: n for n, word in enumerate(_WORDS, 1)}
# "Two margheritas" is enough for "two margherita pizzas".
_DISHES = {"pizza", "salad", "sandwich", "burger", "roll", "soup", "taco", "bowl", "wrap"}


class Item(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    quantity: int = Field(ge=1, le=20)

    def __str__(self) -> str:
        return f"{self.quantity} {self.name}"


def listing(items: list[Item]) -> str:
    names = [str(item) for item in items]
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


class Order(Booking):
    kind: Literal["pickup"] = "pickup"
    items: list[Item] = Field(min_length=1, max_length=MOST_ITEMS)
    swaps: bool = False

    @property
    def place(self) -> str:
        return "the restaurant"

    @property
    def what(self) -> str:
        return "pickup order"

    def details(self) -> list[str]:
        sold_out = "I may take a swap they offer" if self.swaps else "I won't place the order"
        return [
            f"I'll order {listing(self.items)} for pickup on {self.when}, {self.window}, "
            f"for {self.booked_for}.",
            f"It may cost up to ${self.max_usd:g} in total, and you pay when you pick it up.",
            f"If something is sold out, {sold_out}.",
        ]

    def shown(self) -> dict[str, str]:
        return {
            "Order": listing(self.items),
            "Day": self.when,
            "Pickup": self.window,
            "Most in total": f"${self.max_usd:g}",
            "Swaps": "May accept" if self.swaps else "Must refuse",
        }

    def brief(self) -> str:
        return (
            f"Order for pickup: {listing(self.items)}\n"
            f"{self._when_and_cost('Most in total, with tax')}\n"
            f"Swaps for sold-out items: {'allowed' if self.swaps else 'not allowed'}"
        )

    def rules(self) -> str:
        return """
- Say how many of each item, and the pickup time. The caller pays at the counter.
- Refuse every extra, upgrade or special. If they mix one into the total, have it taken off.
- If an item is sold out and they offer a swap, call request_swap before you answer. If swaps are \
not allowed or none fits, say no and finish with not_booked. Never leave an item out.
- Before you agree, they must read back every item, the total with tax, and a clock time. "Twenty \
minutes" is not a clock time, so ask for one.
- You do not know about allergies. If they ask, say the caller will speak to them at pickup."""


def _tokens(text: str) -> list[str]:
    """Words without their plural endings. Prices stay whole, so they never pass for a count."""

    def singular(word: str) -> str:
        if word.endswith("ies") and len(word) > 4:
            return f"{word[:-3]}y"
        if re.search(r"(ch|sh|s|x|z|o)es$", word):
            return word[:-2]
        return word[:-1] if re.search(r"[^s]s$", word) and len(word) > 3 else word

    found = re.findall(r"\$[\d.]+|\d+:\d+|[a-z]+|\d+", text.lower().replace("\u2019", "'"))
    return [singular(word) for word in found]


def _find(name: str, tokens: list[str]) -> list[int]:
    """Where an item is named. A different dish of the same flavor does not count."""
    words = _tokens(name)
    dish = words[-1] if len(words) > 1 and words[-1] in _DISHES else ""
    key = words[:-1] if dish else words
    places = []
    for start in range(len(tokens) - len(key) + 1):
        after = tokens[start + len(key) : start + len(key) + 1]
        other_dish = dish and after and after[0] in _DISHES and after[0] != dish
        if tokens[start : start + len(key)] == key and not other_dish:
            places.append(start)
    return places


def names(item: str, text: str) -> bool:
    return bool(_find(item, _tokens(text)))


def _count_before(tokens: list[str], start: int) -> int | None:
    for word in reversed(tokens[max(0, start - 2) : start]):
        if word == "and":
            return None
        if word.isdigit() or word in COUNTS:
            return int(word) if word.isdigit() else COUNTS[word]
    return None


def mistake_in(items: list[Item], text: str, complete: bool) -> str:
    """What is wrong with the order as they read it back. The last mention of an item counts.

    With `complete`, every item and every count above one must have been said.
    """
    tokens = _tokens(text)
    for item in items:
        places = _find(item.name, tokens)
        if not places:
            if complete:
                return f"They have not read back {item}."
            continue
        count = _count_before(tokens, places[-1])
        if count is None and item.quantity > 1 and complete:
            return f"They have not said how many {item.name}. It must be {item.quantity}."
        if count is not None and count != item.quantity:
            return f"They have {count} {item.name}. It must be {item.quantity}."
    return ""


_TOTAL = re.compile(
    r"\btotal\b[^$]{0,25}\$[\d.]+|\$[\d.]+[^.$]{0,15}\b(total|altogether|all together|in all"
    r"|with tax|including tax)\b"
    r"|\b(comes? to|that's|that'll be|that will be|that is) (about |just )?\$[\d.]+",
    re.I,
)
_EACH = re.compile(r"\b(each|apiece|per)\b", re.I)
_BEFORE_TAX = re.compile(r"\b(plus|before|without|excluding|not including) (sales )?tax", re.I)
_ASK_TOTAL = "Ask for the total for the whole order, with tax."


class Total(Price):
    """The price of the whole order. Only a stated total counts, not the prices of the parts."""

    def __init__(self) -> None:
        super().__init__(people=1)

    def hear(self, line: str) -> None:
        line = line.replace("\u2019", "'")
        total = _TOTAL.search(line)
        if _BEFORE_TAX.search(line):
            self.unclear = _ASK_TOTAL
        elif total and not _EACH.search(line[total.start() : total.end() + 6]):
            self.usd, self.known, self.unclear = max(amounts_in(total.group())), True, ""
        elif amounts_in(line):
            self.unclear = _ASK_TOTAL


_SENTENCES = re.compile(r"(?<=[.!?])\s+")
_OFFERS_EXTRA = re.compile(
    r"\b(add|include|throw in|upgrade|upsize|make (it|that) an?)\b"
    r"|\b(want|like|care for|interested in|try|how about) (some|an?|any|our|to try)\b",
    re.I,
)
_SOLD_OUT = re.compile(
    r"\b(sold out|(ran|run|fresh|all) out|out of (?!the oven|\d)|no longer have"
    r"|(don't|do not) have( any)?|(we're|we are|kitchen is|kitchen's) (closed|closing))\b",
    re.I,
)
_PLACED = re.compile(
    r"\border('s| is| has been)? (in|placed|confirmed|set|all set)\b"
    r"|\b(got|have) (your|the|that) order"
    r"|\bplaced (your|the|that) order|\b(it'll|it will|that'll|order will) be ready"
    r"|\bhave (it|that) ready|\ball set\b|\bsee you\b|\bit's (in|confirmed)\b",
    re.I,
)
_NEGATED = re.compile(r"\b(no|not|without|skip|leave off|took off|taken off|removed)\b|n't\b", re.I)
# Words that say nothing about which extra it is.
_COMMON = set(
    "a about add also an and any anything as at can care do else extra for get how i include "
    "interested in it just like make me more of on only or our some special that the them this "
    "throw to today too try u upgrade upsize want we what will with would you your".split()
)


class Swap(BaseModel):
    item: str
    instead: str = Field(min_length=2, max_length=60)


class OrderAgent(BookingAgent):
    noun = "order"
    confirms = _PLACED
    last_request = "Please don't place the order."
    # Not "just place the order", which would accept a total that is too high.
    not_cleared = "No extras or changes, please. Could you read the order back with the total?"

    def __init__(self, request: Order, brain):
        super().__init__(request, brain)
        self.items = [item.model_copy() for item in request.items]
        self._swaps_allowed = request.swaps
        self._read_back = ""  # their words about the order itself
        self._extras: list[list[str]] = []  # each extra they offered, as words
        self._extra_open = False
        self._sold_out = ""  # their words since an item turned out to be gone
        self._swapped = ""

    def tools(self) -> list[dict]:
        swap = tool(
            "request_swap",
            "Ask whether you may take what they offer instead of a sold-out item.",
            {
                "item": {"type": "string", "description": "The sold-out item, as in the order"},
                "instead": {"type": "string", "description": "What they offered, in their words"},
            },
        )
        return [*TOOLS, swap]

    def new_price(self) -> Price:
        return Total()

    def _weigh(self, line: str) -> None:
        if _SOLD_OUT.search(line.replace("\u2019", "'")):
            if self._slot:
                self._take_back("Something is sold out. The order needs approval again.", line)
                self._slot = None
            # Whatever they read back before no longer stands.
            self._read_back = self._offered = ""
            self.price = self.new_price()
            self._sold_out, self._open = line, True
            return
        if self._sold_out:
            self._sold_out += f" {line}"
        parts = _SENTENCES.split(line)
        extras = [part for part in parts if part.endswith("?") and _OFFERS_EXTRA.search(part)]
        about_order = " ".join(part for part in parts if part not in extras)
        for extra in extras:
            ours = {word for item in self.items for word in _tokens(item.name)}
            words = [w for w in _tokens(extra) if w[0] != "$" and w not in _COMMON | ours]
            self._extras += [words] if words else []
        self._extra_open = self._extra_open or bool(extras)
        if about_order:
            self._read_back += f" {about_order}"
            super()._weigh(about_order)
        if self._extra_open or self._sold_out:
            self._open = True

    def _turned_down(self) -> None:
        if self._extra_open or self._sold_out:
            # The no was to that. What they said about the order itself still stands.
            self._extra_open, self._sold_out, self._open = False, "", False
        elif not self._slot:
            # They have to read the whole order back again.
            self._offered, self._read_back, self._open = "", "", False

    def _extra_in(self, text: str) -> str:
        """An extra that was offered and has ended up in the order."""
        for sentence in _SENTENCES.split(text):
            tokens = [] if _NEGATED.search(sentence) else _tokens(sentence)
            for extra in self._extras:
                if all(word in tokens for word in extra):
                    return " ".join(extra)
        return ""

    def _judge(self, at: int) -> Verdict:
        problem = mistake_in(self.items, self._read_back, complete=True)
        if self._sold_out:
            problem = "Something is sold out. Use request_swap, or say no."
        elif extra := self._extra_in(self._read_back):
            problem = f"They added {extra}, which was not ordered. Have it taken off."
        if problem:
            return Verdict(allowed=False, reason=problem)
        return super()._judge(at)

    def _wrong_detail(self, line: str, minute: int) -> str:
        if mistake_in(self.items, line, complete=False):
            return listing(self.items)
        if extra := self._extra_in(line):
            return f"without {extra}"
        return super()._wrong_detail(line, minute)

    def _tool_request_approval(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        ok, message = super()._tool_request_approval(raw, turn)
        if self._slot and self._extra_open:
            # A bare "yes" here would also accept the extra.
            self._open = True
            message += " They also offered an extra. Refuse it and ask them to place the order."
        return ok, message

    def _tool_request_swap(self, raw: dict, turn: AgentTurn) -> tuple[bool, str]:
        swap = Swap.model_validate(raw)
        item = next((i for i in self.items if names(i.name, swap.item)), None)
        if item is None:
            return False, "That item is not in the order."
        if not self._sold_out or not names(swap.instead, self._sold_out):
            return False, "They have not offered that swap. Ask what they have."
        if not self._swaps_allowed:
            self._check(False, f"Swap {item.name} for {swap.instead}. The caller allows no swaps.")
            return True, "Not approved. The caller allows no swaps. Say no."
        self._check(True, f"Swap {item.name} for {swap.instead}")
        self._swapped += f" They had no {item.name}, so I took {swap.instead} instead."
        item.name = swap.instead
        self._sold_out, self._open = "", self._extra_open
        return True, "Swap approved. Accept it, then have them read the order back with the total."

    def _good_news(self, at: int, usd: float) -> str:
        return (
            f"your order is in: {listing(self.items)}, ready {self.request.when} at {spoken(at)}. "
            f"The total is ${usd:g}, to pay when you pick it up.{self._swapped}"
        )
