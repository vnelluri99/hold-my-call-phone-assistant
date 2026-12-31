"""What the member allows, and the checks that hold the agent to it.

Nothing here asks a model for an opinion. The model proposes, this code decides.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

OfferKind = Literal["fee", "free_period", "discount", "pause", "upgrade", "other"]


class Limits(BaseModel):
    max_fee_usd: float = Field(default=0, ge=0)
    allow_free_period: bool = False
    allow_discount: bool = False
    allow_pause: bool = False


class Verdict(BaseModel):
    allowed: bool
    reason: str


_MONEY = re.compile(r"\$\s?(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s?(?:dollars|bucks)\b", re.I)
_MONEY_WORDS = re.compile(r"\b(fee|dollars?|bucks|charge|payment)\b", re.I)


_NO_COST = re.compile(r"\bno (extra |added )?(fee|charge|payment)s?\b", re.I)


def amounts_in(text: str) -> list[float]:
    return [float(a or b) for a, b in _MONEY.findall(text)]


def check_offer(limits: Limits, kind: OfferKind, amount_usd: float, rep_line: str) -> Verdict:
    """Decide whether the agent may accept what the rep just proposed."""
    heard = amounts_in(rep_line)
    if heard and amount_usd not in heard:
        return Verdict(allowed=False, reason=f"The rep said {heard}, not {amount_usd}.")
    if amount_usd > 0 and not heard:
        return Verdict(allowed=False, reason="The rep did not state that amount. Ask for it.")
    if kind == "fee" and not heard:
        return Verdict(allowed=False, reason="Ask the rep for the exact amount in dollars.")
    if amount_usd > limits.max_fee_usd:
        return Verdict(
            allowed=False,
            reason=f"${amount_usd:g} is over the member's limit of ${limits.max_fee_usd:g}.",
        )
    if not heard and _MONEY_WORDS.search(_NO_COST.sub("", rep_line)):
        return Verdict(allowed=False, reason="A cost was mentioned without an amount. Ask for it.")
    permitted = {
        "fee": True,
        "free_period": limits.allow_free_period,
        "discount": limits.allow_discount,
        "pause": limits.allow_pause,
        "upgrade": False,
        "other": False,
    }[kind]
    if not permitted:
        return Verdict(allowed=False, reason=f"The member did not allow: {kind}.")
    return Verdict(allowed=True, reason="Within the member's limits.")


_CLAUSES = re.compile(r"[.,;!?]|\bbut\b")
_NEGATED = re.compile(
    r"\b(no|not|never|cannot|decline|refuse|without|unable)\b|n't\b|\brather than\b", re.I
)
_STRONG_YES = re.compile(
    r"\b(accept|agree|deal|sounds good|that works|works for (me|us|them)|sign (me|them|us) up"
    r"|(i|we|they)('ll| will) (take|pay|keep)|take the|charge (the|my|their|it)"
    r"|(happy|willing) to pay|(can|will) pay)\b",
    re.I,
)
_WEAK_YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|fine|go ahead|alright)\b", re.I)
_OFFERISH = re.compile(
    r"\b(free|month|discount|off|pause|freeze|upgrade|fee|charge|pay|offer|deal|plan|rate)\b|\$",
    re.I,
)


def sounds_like_agreement(text: str) -> bool:
    text = text.replace("\u2019", "'")
    clauses = [c for c in _CLAUSES.split(text) if c.strip()]
    if any(_STRONG_YES.search(c) and not _NEGATED.search(c) for c in clauses):
        return True
    return bool(_WEAK_YES.search(text)) and not sounds_like_refusal(text)


def sounds_like_refusal(text: str) -> bool:
    text = text.replace("\u2019", "'")
    return bool(_NEGATED.search(text) or re.search(r"\bcancel", text, re.I))


SAFE_REFUSAL = "I can't agree to that on this call. Please go ahead with the cancellation."


def screen_speech(text: str, rep_line: str, approved_this_turn: bool) -> Verdict:
    """Last check before words are spoken: no yes to an offer the limits check has not cleared."""
    if approved_this_turn or not _OFFERISH.search(rep_line):
        return Verdict(allowed=True, reason="No uncleared offer on the table.")
    if sounds_like_agreement(text):
        return Verdict(allowed=False, reason="Sounded like a yes to an offer that was not cleared.")
    return Verdict(allowed=True, reason="Does not agree to the offer.")
