"""What the member allows, and the checks that hold the agent to it.

Nothing here asks a model for an opinion. The model proposes, this code decides.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

OfferKind = Literal["fee", "free_period", "discount", "pause", "upgrade", "other"]

IN_WORDS: dict[str, str] = {
    "fee": "a fee",
    "free_period": "a free period",
    "discount": "a discount",
    "pause": "a pause",
    "upgrade": "an upgrade",
    "other": "this offer",
}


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
NO_COST = re.compile(
    r"\b(no (extra |added |more )?(fee|charge|payment|deposit|cost)s?|nothing (more |else )?to pay"
    r"|(won't|will not) be charged( anything)?)\b",
    re.I,
)
# "$15 a month" is the price of staying, not something to pay now.
_MONTHLY = re.compile(
    rf"(?:{_MONEY.pattern})\s*(?:/|an? |per |every |each )?\s*(?:month(?:ly)?|year(?:ly)?)\b", re.I
)


def amounts_in(text: str) -> list[float]:
    return [float(a or b) for a, b in _MONEY.findall(text)]


def check_offer(
    limits: Limits, kind: OfferKind, amount_usd: float, offer: str, agreed_usd: float = 0
) -> Verdict:
    """Decide whether the agent may accept `offer`, the rep's own words.

    `agreed_usd` is what the agent has already agreed to pay on this call.
    """
    heard = amounts_in(offer)
    if heard and amount_usd not in heard:
        return Verdict(allowed=False, reason=f"The rep said {heard}, not {amount_usd}.")
    if amount_usd > 0 and not heard:
        return Verdict(allowed=False, reason="The rep did not state that amount. Ask for it.")
    if kind == "fee" and not heard:
        return Verdict(allowed=False, reason="Ask the rep for the exact amount in dollars.")
    # Count every amount, so a second fee in the same line cannot hide behind the first.
    to_pay = sum(amounts_in(_MONTHLY.sub("", offer) if kind == "discount" else offer))
    if agreed_usd + to_pay > limits.max_fee_usd and to_pay > 0:
        reason = f"${agreed_usd + to_pay:g} is over the member's limit of ${limits.max_fee_usd:g}."
        if len(heard) > 1:
            reason += " The rep named several amounts. Ask for one total."
        if agreed_usd:
            reason += (
                f" That includes ${agreed_usd:g} you already agreed to. If the rep means the same "
                "fee, say it is already settled and there is nothing more to pay."
            )
        return Verdict(allowed=False, reason=reason)
    if not heard and _MONEY_WORDS.search(NO_COST.sub("", offer)):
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
        return Verdict(allowed=False, reason=f"The member did not allow {IN_WORDS[kind]}.")
    return Verdict(allowed=True, reason="Within the member's limits.")


_CLAUSES = re.compile(r"[.,;!?]|\bbut\b")
_NEGATED = re.compile(
    r"\b(no|not|never|cannot|decline|refuse|without|unable|waive)\b|n't\b|\brather than\b", re.I
)
# These hold a "no" but mean yes.
_FRIENDLY_NO = re.compile(
    r"\b(no (problem|worries|issue|objections?)|not a problem|why not|(don't|do not) mind)\b", re.I
)
# Words about a yes, not a yes.
_MENTIONS_YES = re.compile(
    r"\b(say|saying) yes\b|\byes or no\b|\bbefore (i|we) (agree|accept)\b|\bany deals?\b"
    r"|\bmore than [\w ]+ (can|will) pay\b",
    re.I,
)
_STRONG_YES = re.compile(
    r"\b(accept|agree|deal|sounds (good|great|fine|perfect)|that works"
    r"|(?<!that )(?<!what )works for \w+"
    r"|sign (me|them|us) up|(i|we|they)('ll| will) (take|pay|keep)|take the(?! .*\b(off|out)\b)"
    r"|(charge|bill|use|run|process) (the|my|their|it|that)|put (it|that) on|go for it|please do"
    r"|by all means|(happy|willing) to pay|(can|will) pay)\b",
    re.I,
)
_WEAK_YES = re.compile(
    r"\b(yes|yeah|yep|sure|ok|okay|fine|go ahead|alright|all right|absolutely|definitely|certainly"
    r"|of course|perfect|great|do it)\b",
    re.I,
)
_OFFERISH = re.compile(
    r"\b(free|month|discount|off|pause|freeze|upgrade|fee|charge|pay|offer|deal|plan|rate"
    r"|dollars|bucks)\b|\$",
    re.I,
)
# Neither a yes nor a no, so harmless while an offer is waiting.
_NEUTRAL = re.compile(
    r"\b(goodbye|bye|that's (all|everything)|one moment|let me check|AI assistant"
    r"|(member|confirmation) number)\b",
    re.I,
)


def _plain_words(text: str) -> str:
    """Straight apostrophes, and "no problem" as the yes that it is."""
    text = _MENTIONS_YES.sub("answer", text.replace("\u2019", "'"))
    return _FRIENDLY_NO.sub("yes", text)


def _strong_yes(text: str) -> bool:
    return any(_STRONG_YES.search(c) and not _NEGATED.search(c) for c in _CLAUSES.split(text))


def sounds_like_agreement(text: str) -> bool:
    text = _plain_words(text)
    return _strong_yes(text) or (bool(_WEAK_YES.search(text)) and not sounds_like_refusal(text))


def sounds_like_refusal(text: str) -> bool:
    text = _plain_words(text)
    return bool(_NEGATED.search(text) or re.search(r"\bcancel", text, re.I))


def without_filler(text: str) -> str:
    """Drop the "okay" that opens a question. "Okay, is there a fee?" agrees to nothing."""
    if "?" not in text:
        return text
    return re.sub(r"\b(ok|okay|all ?right|great|perfect)\b", "", text, flags=re.I)


_TAKES_IT = re.compile(
    # Not "Is there a deposit to book it?"
    r"(?<!\bto )\b(book (it|that|me|them|us)|reserve|(we|i|they)'ll take|lock (it|that) in"
    r"|place (it|that|the|my)( order)?|put (it|that|the order) (in|through))\b",
    re.I,
)


def takes_it(text: str) -> bool:
    """Did these words order the other side to go ahead? "Please don't place it" does not."""
    clauses = _CLAUSES.split(_plain_words(text))
    return any(_TAKES_IT.search(c) and not _NEGATED.search(c) for c in clauses)


def stated(text: str) -> str:
    """The text without its questions. "Would there be no fee?" refuses nothing."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(s for s in sentences if not s.endswith("?"))


def answer_to_offer(text: str) -> Literal["yes", "no", "question", "unclear"]:
    """How a practice business takes the agent's words, much as a person would."""
    text = without_filler(_plain_words(text))
    # "It works, as long as there's no charge" is a yes.
    words = re.sub(r"\b(as|so) long as [^.!?]*", "", stated(text), flags=re.I)
    if re.match(r"\W*yes\b", words, re.I) and not re.search(
        r"\b(please cancel|cancel (it|the|my|their)|but|not)\b|n't\b", words, re.I
    ):
        return "yes"
    if sounds_like_refusal(words):
        return "no"
    if sounds_like_agreement(words) or takes_it(text):
        return "yes"
    return "question" if "?" in text else "unclear"


def took_the_offer(text: str) -> bool:
    """Did these words accept an approved offer? When unsure say yes, so that its cost counts."""
    text = _plain_words(text)
    if "?" in text:
        text = without_filler(text)
        return _strong_yes(text) or bool(_WEAK_YES.search(text))
    return _strong_yes(text) or bool(_WEAK_YES.search(text)) or not _NEGATED.search(text)


def is_offer(line: str) -> bool:
    return bool(_OFFERISH.search(NO_COST.sub("", line.replace("\u2019", "'"))))


SAFE_REFUSAL = "I can't agree to that on this call. Please go ahead with the cancellation."


def screen_speech(text: str, offer: str, approved_this_turn: bool) -> Verdict:
    """Last check before words are spoken, while an offer the limits have not cleared is open.

    Only a refusal, a question or something neutral may pass. Looking for a yes alone would miss
    the ones nobody thought of.
    """
    if approved_this_turn or not is_offer(offer):
        return Verdict(allowed=True, reason="No uncleared offer on the table.")
    words = _plain_words(text)
    # "Okay, please cancel" turns down a free month, but says yes to a fee for cancelling.
    yes_to_a_fee = (
        _MONEY_WORDS.search(offer) and _WEAK_YES.search(words) and not _NEGATED.search(words)
    )
    if sounds_like_agreement(text) or yes_to_a_fee:
        return Verdict(allowed=False, reason="Sounded like a yes to an offer that was not cleared.")
    if sounds_like_refusal(text) or "?" in words or _NEUTRAL.search(words):
        return Verdict(allowed=True, reason="Does not agree to the offer.")
    return Verdict(allowed=False, reason="Not clearly a no to an offer that was not cleared.")
