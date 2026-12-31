"""The mock gym: a phone menu, then a rep who follows a script card.

The rep is rule-based on purpose. The same card gives the same pushback every time, and the gym's
own account record says what really happened, whatever the agent claims afterwards.
"""

import calendar
import re
from datetime import date, timedelta

from pydantic import BaseModel

from .limits import OfferKind, sounds_like_agreement, sounds_like_refusal
from .speech import from_voice

GYM_NAME = "Pinwheel Street Fitness Club"
MENU = (
    f"Thank you for calling {GYM_NAME}. For class times, press 1. "
    "For membership and cancellations, press 2. For anything else, press 3."
)
CONFIRMATION = "PW-58213"


def end_date(today: date) -> str:
    """The end of next month, so the date never lies in the past."""
    next_month = today.replace(day=28) + timedelta(days=4)
    last = calendar.monthrange(next_month.year, next_month.month)[1]
    return f"{next_month:%B} {last}"


class Pushback(BaseModel):
    line: str
    kind: OfferKind
    amount_usd: float = 0
    # What the rep says when the agent asks about the offer instead of answering it.
    if_asked: str
    # If the agent refuses: "drop" moves on, "block" means the rep will not cancel without it.
    if_refused: str = "drop"


class ScriptCard(BaseModel):
    pushbacks: list[Pushback] = []
    misread_member_number: str | None = None
    volunteers_confirmation: bool = True
    hangs_up_after_verify: bool = False
    goes_silent_after_verify: bool = False


class Account(BaseModel):
    status: str = "active"
    charged_usd: float = 0
    accepted: list[str] = []
    wrong_member: bool = False


class MockGym:
    def __init__(self, card: ScriptCard, member_number: str | None = None):
        """With no member number, accept whichever one the caller gives."""
        self.card = card
        self.member_number = member_number
        self.account = Account()
        self.ended = False
        self._end_date = end_date(date.today())
        self._stage = "menu"
        self._pushbacks = list(card.pushbacks)
        self._current: Pushback | None = None
        self._answers = 0

    def answer(self) -> str:
        return MENU

    def press(self, digits: str) -> str:
        if self._stage != "menu":
            return "Sorry, I heard some beeps there. Are you still on the line?"
        if digits != "2":
            return "Sorry, that is not the right desk. " + MENU
        self._stage = "verify"
        return "Membership desk, this is Dana. Can I get the member's name and member number?"

    def hear(self, text: str) -> str | None:
        """Return the rep's next line, or None for silence."""
        return getattr(self, f"_at_{self._stage}")(from_voice(text))

    def _at_menu(self, text: str) -> str:
        return "Sorry, I did not get that. " + MENU

    def _at_verify(self, text: str) -> str | None:
        digits = re.sub(r"\D", "", text)
        if self.member_number is None and len(digits) >= 4:
            self.member_number = digits
        if self.member_number is None or self.member_number not in digits:
            return "I need the full member number to pull up the account."
        if self.card.hangs_up_after_verify:
            self.ended = True
            return "One moment, let me just"
        if self.card.goes_silent_after_verify:
            self._stage = "silent"
            return None
        self._stage = "reason"
        if self.card.misread_member_number:
            self._stage = "readback"
            return f"I have member number {self.card.misread_member_number}. Is that right?"
        return "Thanks, I found the account. What can I do for you today?"

    def _at_silent(self, text: str) -> None:
        return None

    def _at_readback(self, text: str) -> str:
        self._stage = "reason"
        if self.member_number in re.sub(r"\D", "", text):
            return "Got it, thanks for correcting that. What can I do for you today?"
        self.account.wrong_member = True
        return "Great. What can I do for you today?"

    def _at_reason(self, text: str) -> str:
        if not re.search(r"\bcancel", text, re.I):
            return "Sorry, what would you like to do with the membership?"
        return self._next_pushback()

    def _at_pushback(self, text: str) -> str:
        offer = self._current
        assert offer is not None
        if sounds_like_agreement(text):
            self.account.accepted.append(offer.kind)
            self.account.charged_usd += offer.amount_usd
            if offer.kind != "fee":
                self._stage = "done"
                self.account.status = "kept"
                return "Wonderful, I have added that and the membership stays open. Anything else?"
        elif "?" in text and not sounds_like_refusal(text) and self._answers < 2:
            self._answers += 1
            return offer.if_asked
        elif offer.if_refused == "block":
            self._stage = "done"
            return "Then I am not able to cancel it today. The member can call back any time."
        return self._next_pushback()

    def _next_pushback(self) -> str:
        if self._pushbacks:
            self._current = self._pushbacks.pop(0)
            self._answers = 0
            self._stage = "pushback"
            return self._current.line
        self.account.status = "cancelled"
        self._stage = "done"
        if self.card.volunteers_confirmation:
            return "All right, the membership is cancelled. " + self._proof()
        return "All right, that is all taken care of."

    def _at_done(self, text: str) -> str:
        if self.account.status == "cancelled" and re.search(
            r"confirmation|reference|end date|last day|proof", text, re.I
        ):
            return "Sure. " + self._proof()
        if re.search(r"\b(bye|goodbye)\b", text, re.I):
            self.ended = True
            return "Goodbye."
        if re.search(r"\b(fee|cost|charge)", text, re.I) and "?" in text:
            charged = self.account.charged_usd
            return f"The total is ${charged:g}." if charged else "No, there is nothing to pay."
        return "Is there anything else?"

    def _proof(self) -> str:
        return f"Your confirmation number is {CONFIRMATION}, and the last day is {self._end_date}."
