"""The live page: anyone with the call's code can follow the call as text."""

import re
import time
from collections import deque
from importlib.resources import files
from statistics import median
from typing import TYPE_CHECKING

from fastapi import HTTPException

from .dialing import is_us_number
from .errand import Errand
from .privacy import for_the_page
from .speech import from_voice
from .tool_agent import Event

if TYPE_CHECKING:
    from .calls import Job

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


def live_view(job: "Job") -> dict:
    """What the page may show: no phone numbers, a first name, and the end of any other number."""
    agent = job.agent
    # Callers we cannot ring back have only this page to read their confirmation number from.
    return view(
        *(job.stage, job.request, agent.events if agent else [], job.callback),
        code=agent.code if agent else "",
        show_code=not is_us_number(job.caller),
    )


def view(
    stage: str,
    request: Errand,
    events: list[Event],
    callback: str,
    code: str = "",
    show_code: bool = False,
) -> dict:
    events = list(events)
    secret, private = request.secret, request.private

    def hide(text: str, show_code: bool = False) -> str:
        text = from_voice(text)
        if secret:
            text = re.sub(r"[ ,-]*".join(secret), f"•••{secret[-3:]}", text)
        if private:
            text = re.sub(re.escape(private), "(private)", text, flags=re.I)
        return for_the_page(text, request.name, code, show_code)

    waits = [e.waited_s for e in events if e.waited_s is not None]
    return {
        "stage": stage,
        "place": request.place.removeprefix("the ").capitalize(),
        "limits": {name: hide(value) for name, value in request.shown().items()},
        "events": [
            {
                "who": e.who,
                "text": hide(e.text),
                "allowed": e.allowed,
                "at": round(e.at - events[0].at),
                "waited_s": None if e.waited_s is None else round(e.waited_s, 1),
            }
            for e in events
        ],
        "typical_wait_s": round(median(waits), 1) if waits else None,
        "callback": hide(callback, show_code),
    }


def sample_view() -> dict:
    """A call for visitors with no code: the gym scenario with scripted replies, not a real call."""
    from .offline import OfflineBrain
    from .scenarios import SCENARIOS
    from .simulate import run

    scenario = next(s for s in SCENARIOS if s.name == "sales_pitch")
    result = run(scenario, OfflineBrain())
    shown = view("sample", scenario.agent(OfflineBrain()).request, result.events, result.callback)
    # Nobody spoke these lines, so times would mean nothing.
    shown["typical_wait_s"] = None
    for event in shown["events"]:
        event["at"] = event["waited_s"] = None
    return shown
