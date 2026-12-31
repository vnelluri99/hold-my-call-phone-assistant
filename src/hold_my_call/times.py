"""Times and days as people say them. Nobody says AM or PM twice, so we often have to guess."""

import re
from datetime import date, timedelta

_HOURS = "one two three four five six seven eight nine ten eleven twelve".split()
_MINUTES = {
    "oh five": 5,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty five": 45,
    "forty-five": 45,
    "fifty": 50,
}
_HOUR = "|".join(_HOURS)
_MINUTE = "|".join(sorted(_MINUTES, key=len, reverse=True))
_SPOKEN = re.compile(rf"\b({_HOUR}) ({_MINUTE})\b(?! (?:dollars|bucks))", re.I)
_RELATIVE = re.compile(rf"\b(half past|quarter past|quarter to) ({_HOUR}|\d{{1,2}})\b", re.I)
_WORD_HOUR = re.compile(
    rf"\b({_HOUR})(?= ?(?:o'clock|[ap]\.?m\b))|(?<=\bat )({_HOUR})\b(?! (?:dollars|bucks))"
    rf"|(?<=\bbetween )({_HOUR})\b",
    re.I,
)
_CLOCK = re.compile(
    r"(?<![\d$:.])(\d{1,2})(?::(\d{2})| (\d{2})(?= ?[ap]\.?m))?\s*(o'clock|[ap]\.?m\b\.?)?"
    r"(?!\d|:\d|\.\d|st\b|nd\b|rd\b|th\b)",
    re.I,
)
# Numbers after these are times even without a colon or AM/PM.
_CUE = re.compile(
    r"\b(at|around|about|by|between|and|or|from|to|until|till|after|before|do|have|is|meant"
    r"|make (it|that)|(booked|down|set|in|scheduled|reserved|confirmed) for)\s*$",
    re.I,
)
_NOT_A_TIME = re.compile(
    r"^\s*(people|persons?|guests?|of (us|you|them)|minutes?|mins|hours?|days?|months?|weeks?"
    r"|dollars|bucks|%|percent)\b",
    re.I,
)

# "2 pizzas and 1 salad" is a list, but "6 and 7 on Friday" are times. After these words a bare
# number is a time only if one of the words below, or nothing, follows it.
_WEAK_CUE = re.compile(r"\b(and|or|do|have|is|for|from|to)\s*$", re.I)
_AFTER_A_TIME = re.compile(
    r"^\s*($|[^\sa-z]|(and|or|for|on|at|if|that|would|is|in|tonight|today|tomorrow|works?|open"
    r"|available|free|left|then|either|instead|with|but|to|because|so|as|sharp|please|thanks|okay"
    r"|exactly|(mon|tues|wednes|thurs|fri|satur|sun)day)\b)",
    re.I,
)

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = [
    *("january", "february", "march", "april", "may", "june"),
    *("july", "august", "september", "october", "november", "december"),
]
_WEEKDAY = re.compile(rf"\b({'|'.join(_DAYS)})s?\b", re.I)
_DATE = re.compile(rf"\b({'|'.join(_MONTHS)}) (\d{{1,2}})(?:st|nd|rd|th)?\b(?!:)", re.I)
_DAY_OF_MONTH = re.compile(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b", re.I)
_TOMORROW = re.compile(r"\btomorrow\b", re.I)
# Not "What can I do for you today?"
_TODAY = re.compile(
    r"\b(today|tonight) (at|around)\b|\b(booked|down|set) for (today|tonight)\b", re.I
)
_WEEK_LATER = re.compile(r"\b(next|following) week\b|\b(a|the) week (after|later|from)\b", re.I)


def _hour(word: str) -> int:
    return int(word) if word.isdigit() else _HOURS.index(word.lower()) + 1


def _to_digits(text: str) -> str:
    def relative(match: re.Match) -> str:
        hour = _hour(match[2])
        if match[1].lower() == "quarter to":
            return f"{hour - 1 or 12}:45"
        return f"{hour}:{'30' if match[1].lower() == 'half past' else '15'}"

    text = text.replace("\u2019", "'")
    text = re.sub(r"\b(noon|midday)\b", "12:00 PM", text, flags=re.I)
    text = re.sub(r"(?<=\w) in the morning\b", " AM", text, flags=re.I)
    text = re.sub(r"(?<=\w) (in the (afternoon|evening)|at night)\b", " PM", text, flags=re.I)
    text = _RELATIVE.sub(relative, text)
    text = _SPOKEN.sub(lambda m: f"{_hour(m[1])}:{_MINUTES[m[2].lower()]:02}", text)
    return _WORD_HOUR.sub(lambda m: str(_hour(m[1] or m[2] or m[3])), text)


def times_in(text: str) -> list[tuple[int, str]]:
    """Each time said, as minutes on a 12-hour clock with "am", "pm" or ""."""
    text = _to_digits(text)
    found = []
    for match in _CLOCK.finditer(text):
        hour, minute = int(match[1]), int(match[2] or match[3] or 0)
        half = re.sub(r"[^apm]", "", (match[4] or "").lower().replace("o'clock", ""))
        marked = match[2] or match[3] or match[4]
        if not marked and not _CUE.search(text[: match.start()]):
            continue
        if not marked and _NOT_A_TIME.search(text[match.end() :]):
            continue
        if (
            not marked
            and _WEAK_CUE.search(text[: match.start()])
            and not _AFTER_A_TIME.search(text[match.end() :])
        ):
            continue
        if hour > 23 or minute > 59 or (hour > 12 and not match[2]) or hour == 0:
            continue
        if hour > 12:
            half = "pm"
        found.append((hour % 12 * 60 + minute, half))
    return found


def said(minute_of_day: int, text: str) -> bool:
    """Did they say this time? "7:30" matches both halves of the day, "7:30 PM" only one."""
    halves = {half for time, half in times_in(text) if time == minute_of_day % 720}
    return ("pm" if minute_of_day >= 720 else "am") in halves or halves == {""}


def another_day(text: str, day: date, today: date) -> bool:
    """Did they name a day, and not the one asked for?"""
    weekdays = {name.lower() for name in _WEEKDAY.findall(text)}
    if weekdays and _DAYS[day.weekday()] not in weekdays:
        return True
    dates = {(_MONTHS.index(month.lower()) + 1, int(n)) for month, n in _DATE.findall(text)}
    dates |= {(day.month, int(n)) for n in _DAY_OF_MONTH.findall(text)}
    if dates:
        return (day.month, day.day) not in dates
    if weekdays and not _WEEK_LATER.search(text):
        return False
    near = [today] if _TODAY.search(text) else []
    near += [today + timedelta(days=1)] if _TOMORROW.search(text) else []
    if near:
        return day not in near
    return bool(_WEEK_LATER.search(text)) and day - today < timedelta(days=7)


def spoken(minute_of_day: int) -> str:
    hour, minute = divmod(minute_of_day, 60)
    return f"{hour % 12 or 12}{f':{minute:02}' if minute else ''} {'PM' if hour >= 12 else 'AM'}"
