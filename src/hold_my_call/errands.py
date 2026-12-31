"""The errands on offer: which agent carries each one out, and which practice business answers."""

from datetime import date, timedelta
from typing import Literal, Protocol

from .agent import GymAgent, Request
from .booking import Booking, BookingAgent
from .brain import Brain
from .business import BookingCard, MockBusiness, Slot
from .errand import Errand, ErrandAgent
from .gym import MockGym
from .kitchen import KitchenCard, MockKitchen
from .limits import Limits
from .order import Item, Order, OrderAgent
from .scenarios import SCENARIOS, Scenario

Kind = Literal["gym", "restaurant", "plumber", "doctor", "dentist", "pickup"]

# What the practice businesses say on the phone. The gym's script comes from GYM_SITUATION.
CARDS: dict[str, BookingCard] = {
    "restaurant": BookingCard(
        slots=[Slot(at="later"), Slot(at="inside", price="There's a $5 deposit per person.")]
    ),
    "plumber": BookingCard(
        slots=[
            Slot(at="inside", price="It's $140 an hour."),
            Slot(at="inside", price="It's $95 for the visit, all in."),
        ]
    ),
    "doctor": BookingCard(slots=[Slot(at="later"), Slot(at="inside")], asks_private=True),
    "dentist": BookingCard(
        slots=[
            Slot(at="inside", price="There's an $80 booking fee."),
            Slot(at="inside", price="There's a $25 new patient fee."),
        ]
    ),
}
KITCHEN = KitchenCard(price_each=11, extra="garlic bread", extra_usd=5)


class Business(Protocol):
    ended: bool

    def answer(self) -> str: ...
    def press(self, digits: str) -> str | None: ...
    def hear(self, text: str) -> str | None: ...


def kind_of(request: Errand) -> Kind:
    return request.kind if isinstance(request, Booking) else "gym"


def load(kind: str, data: str) -> Errand:
    form = {"gym": Request, "pickup": Order}.get(kind, Booking)
    return form.model_validate_json(data)


def agent_for(request: Errand, brain: Brain) -> ErrandAgent:
    if isinstance(request, Order):
        return OrderAgent(request, brain)
    if isinstance(request, Booking):
        return BookingAgent(request, brain)
    assert isinstance(request, Request)
    return GymAgent(request, brain)


def business_for(kind: Kind, situation: str = "sales_pitch") -> Business:
    if kind == "pickup":
        return MockKitchen(KITCHEN)
    if kind != "gym":
        return MockBusiness(kind, CARDS[kind])
    card = next(s.card for s in SCENARIOS if isinstance(s, Scenario) and s.name == situation)
    return MockGym(card)


def sample(kind: Kind, today: date) -> Errand:
    """Made-up details for someone who only wants to see it work."""
    if kind == "gym":
        return Request(member_name="Robin Vale", member_number="44172093", limits=Limits())
    friday = today + timedelta(days=(4 - today.weekday()) % 7 or 7)
    who = {"booked_for": "Robin Vale", "asked_on": today, "day": friday}
    evening = {"earliest": 18 * 60, "latest": 20 * 60}
    morning = {"earliest": 9 * 60, "latest": 12 * 60}
    if kind == "pickup":
        pizzas = Item(name="margherita pizzas", quantity=2)
        salad = Item(name="caesar salad", quantity=1)
        return Order(**who, **evening, max_usd=40, items=[pizzas, salad])
    details = {
        "restaurant": {**evening, "max_usd": 20, "people": 4},
        "plumber": {**morning, "max_usd": 100, "problem": "the kitchen sink is leaking"},
        "doctor": {**morning, "problem": "a yearly checkup"},
        "dentist": {**morning, "max_usd": 30, "problem": "a cleaning", "new_patient": True},
    }[kind]
    return Booking(kind=kind, **who, **details)
