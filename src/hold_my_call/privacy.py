"""What must not be said aloud, passed on or shown. Plain rules, not a model."""

import re

from .limits import amounts_in
from .speech import from_voice

CANT_SHARE = "I'm sorry, I can't share that."

_SENTENCES = re.compile(r"[^.!?]+(?:\.(?=\d)[^.!?]+)*[.!?]*")
# "They can pay up to $40" gives away the limit, whatever the number.
_LIMIT = re.compile(
    r"\b(limit|budget|at most|up to|no more than|max|maximum|(the|their) most)\b", re.I
)
_MONEY = re.compile(r"\$|\b(dollars?|bucks|hundred)\b", re.I)
_PHONE = r"\b(phones?|calls?|calling|talking|speaking|speech)\b"
_HARD = (
    r"\b(anxious|nervous|scared|afraid|uncomfortable|hates?|struggles?|struggling|hard|difficult)\b"
)
_FINDS_IT_HARD = re.compile(
    r"\b(anxiety|phobia|stutter\w*|stammer\w*|autis\w+|disab(led|ility)"
    r"|speech (difficulty|impediment|disorder|problem))\b"
    rf"|\b(they|he|she|who|member|caller|someone)\b[^.!?]*{_HARD}[^.!?]*{_PHONE}"
    rf"|\b(they|he|she|who|member|caller|someone) (finds?|has|have)\b[^.!?]*{_PHONE}[^.!?]*{_HARD}",
    re.I,
)
_LONG_NUMBER = re.compile(r"\d(?:[ -]?\d){6,}")


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def shares_too_much(
    words: str, heard: str, limit_usd: float, priced_usd: float = 0, may_say: tuple[str, ...] = ()
) -> str:
    """Why these words may not be said to a business, or nothing.

    `heard` is what the business has said, `priced_usd` its price as we added it up, and `may_say`
    the caller's own details that this business needs.
    """
    words = from_voice(words.replace("\u2019", "'"))
    for ours in filter(None, may_say):
        words = re.sub(re.escape(ours), "", words, flags=re.I)
    # Unless that is what the visit is for.
    if _FINDS_IT_HARD.search(words) and not any(_FINDS_IT_HARD.search(o) for o in may_say):
        return "Never say what the caller finds hard."
    theirs = {*amounts_in(heard), priced_usd, 0.0}
    for sentence in _SENTENCES.findall(words):
        states_limit = "?" not in sentence and _LIMIT.search(sentence) and _MONEY.search(sentence)
        if states_limit or (limit_usd in amounts_in(sentence) and limit_usd not in theirs):
            return "Never say the most the caller will pay."
    known = _digits(heard)
    if any(_digits(number) not in known for number in _LONG_NUMBER.findall(words)):
        return "Never give out a number like that."
    return ""


_CARD = re.compile(r"(?<!\d)\d(?:[ ,-]*\d){12,18}(?!\d)")
_SOCIAL = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_SENSITIVE = re.compile(
    r"\b(credit card|debit card|card number|cvv|cvc|security code|social security"
    r"|pin number|password|bank account|routing number)\b",
    re.I,
)
_SOME_DIGITS = re.compile(r"(?<![\d$:.])\d(?:[ ,-]*\d){2,}(?![\d:])")
REMOVED = "(number removed)"


def without_card_numbers(text: str) -> tuple[str, bool]:
    """The text with card numbers and the like taken out, and whether there were any."""
    clean = _CARD.sub(REMOVED, _SOCIAL.sub(REMOVED, text))
    if _SENSITIVE.search(clean) and not re.search(r"\b(member|gym)", clean, re.I):
        clean = _SOME_DIGITS.sub(REMOVED, clean)
    return clean, clean != text


_ADDRESS = re.compile(
    r"\b\d+ (\w+ ){1,3}(street|st|avenue|ave|road|rd|drive|dr|lane|ln|boulevard|blvd|court|ct"
    r"|way)\b",
    re.I,
)


def is_personal(reason: str) -> bool:
    """Does a reason for a visit hold an address or a long number?"""
    return bool(_ADDRESS.search(reason) or re.search(r"\d(?:[ -]?\d){4,}", reason))


# A code as it sounds or looks: "PW-58213", "4417". Not "$1200".
_CODE = re.compile(r"(?<![\w$.:•-])(?:[A-Z]{1,4}[ -]?)?\d{4,}(?!\w)")


def for_the_page(text: str, name: str, code: str = "", show_code: bool = False) -> str:
    """Only a first name and the end of any number, because anyone with the code can look."""
    first, _, rest = name.partition(" ")
    if rest:
        text = re.sub(rf"\b{re.escape(name)}\b", first, text, flags=re.I)
        text = re.sub(rf"\b{re.escape(rest)}\b", "•••", text)
    if show_code:
        return text
    if letters := re.sub(r"\W", "", code):
        text = re.sub(r"[ ,-]*".join(letters), f"•••{letters[-3:]}", text, flags=re.I)
    return _CODE.sub(lambda m: f"•••{m.group()[-3:]}", text)
