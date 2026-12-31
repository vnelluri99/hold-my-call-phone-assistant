"""The live page: anyone with the call's code can follow the gym call as text."""

import re
import time
from collections import deque
from importlib.resources import files

from fastapi import HTTPException

from .calls import Job
from .speech import from_voice

LIVE_PAGE = files(__package__).joinpath("live.html").read_text()

PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class GuessLimit:
    """Slows down anyone trying codes at random. Shared by all visitors."""

    def __init__(self, most: int = 30, per_s: float = 60):
        self._most, self._per_s = most, per_s
        self._times: deque[float] = deque()

    def check(self) -> None:
        while self._times and self._times[0] < time.monotonic() - self._per_s:
            self._times.popleft()
        if len(self._times) >= self._most:
            raise HTTPException(429)

    def wrong(self) -> None:
        self._times.append(time.monotonic())


def live_view(job: Job) -> dict:
    """What the page may show. No phone numbers, and only the end of the member number."""
    limits = job.request.limits
    events = list(job.agent.events) if job.agent else []
    number = job.request.member_number

    def hide(text: str) -> str:
        spoken = r"[ ,-]*".join(number)
        return re.sub(spoken, f"•••{number[-3:]}", from_voice(text))

    return {
        "stage": job.stage,
        "limits": {
            "Most it may pay": f"${limits.max_fee_usd:g}",
            "Free period": _may(limits.allow_free_period),
            "Discount": _may(limits.allow_discount),
            "Pause": _may(limits.allow_pause),
        },
        "events": [
            {
                "who": e.who,
                "text": hide(e.text),
                "allowed": e.allowed,
                "at": round(e.at - events[0].at),
            }
            for e in events
        ],
        "callback": hide(job.callback),
    }


def _may(allowed: bool) -> str:
    return "May accept" if allowed else "Must refuse"
