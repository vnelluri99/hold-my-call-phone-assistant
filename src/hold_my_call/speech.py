"""Numbers survive a phone call only if both ends say and hear them the same way."""

import re

_ONES = "zero one two three four five six seven eight nine".split()
_TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_VALUE = {w: i for i, w in enumerate(_ONES + _TEENS)} | {
    w: 20 + 10 * i for i, w in enumerate(_TENS)
}
_DIGIT = {w: str(i) for i, w in enumerate(_ONES)} | {"oh": "0"}

_NUMBER = rf"(?:(?:{'|'.join(_TENS)})(?:[ -](?:{'|'.join(_ONES[1:])}))?|{'|'.join(_ONES + _TEENS)})"
_SPOKEN_DOLLARS = re.compile(rf"\b({_NUMBER}) (?:dollars?|bucks)\b", re.I)
_SPOKEN_DIGITS = re.compile(
    rf"\b(?:{'|'.join(_DIGIT)})(?:[ ,-]+(?:{'|'.join(_DIGIT)})){{3,}}\b", re.I
)
_SPACED_DIGITS = re.compile(r"(?<!\d)\d(?:[ ,-]+\d(?!\d)){3,}")
_LONG_NUMBER = re.compile(r"(?<![\d$.])\d{5,}")


def for_voice(text: str) -> str:
    """Read long numbers digit by digit, not as millions."""
    return _LONG_NUMBER.sub(lambda m: " ".join(m.group()), text)


def from_voice(text: str) -> str:
    """Turn spoken numbers back into figures the limits check can read."""
    text = _SPOKEN_DOLLARS.sub(
        lambda m: f"${sum(_VALUE[w] for w in re.split(r'[ -]', m.group(1).lower()))}", text
    )
    text = _SPOKEN_DIGITS.sub(
        lambda m: "".join(_DIGIT[w] for w in re.findall(r"[a-z]+", m.group().lower())), text
    )
    return _SPACED_DIGITS.sub(lambda m: re.sub(r"\D", "", m.group()), text)


def spoken_address(host: str) -> str:
    """A web address as a person would read it out."""
    return host.replace(".", " dot ").replace("-", " dash ")
