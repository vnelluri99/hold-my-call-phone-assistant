"""Links the three calls: someone rings us, we make their call, then we ring them back."""

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import ValidationError

from .dialing import DialPolicy, DialRefused, is_us_number
from .errand import Errand, ErrandAgent
from .errands import Kind, kind_of, load
from .intake import CannotCall
from .live import live_view
from .store import KEEP_S, Store

log = logging.getLogger(__name__)

# At Twilio's December 2026 US prices: 3 minutes of someone telling us what they want...
FIRST_CALL_USD = 0.25
# ...then both ends of a 4-minute call, plus a callback of up to 3 minutes to talk it over.
ESTIMATED_USD = 1.0


class Phone(Protocol):
    def dial(self, to: str, path: str, status_path: str) -> None:
        """Ring a number. Once answered, Twilio asks `path` what to do."""


class PhoneError(Exception):
    pass


@dataclass
class Job:
    caller: str
    request: Errand
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    agent: ErrandAgent | None = None
    answered: bool = False  # by the practice business
    callback: str = ""
    code: str = field(default_factory=lambda: f"{secrets.randbelow(10**6):06}")
    created: float = field(default_factory=time.time)
    rung_again: bool = False
    delivered: bool = False  # someone who said they are the caller has heard the result

    @property
    def kind(self) -> Kind:
        return kind_of(self.request)

    @property
    def first_name(self) -> str:
        return self.request.name.split()[0]

    @property
    def can_retry(self) -> bool:
        return self.agent is not None and self.agent.can_retry

    @property
    def stage(self) -> str:
        if self.callback:
            return "finished"
        return "talking" if self.agent else "ringing"


def mask(number: str) -> str:
    return f"***{number[-4:]}"


class Switchboard:
    """Runs the calls in progress from memory, and keeps finished ones in the store."""

    def __init__(self, phone: Phone, policy: DialPolicy, store: Store | None = None):
        self.phone = phone
        self.policy = policy
        self.store = store or Store()
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, caller: str, request: Errand) -> str:
        """Make the call and return the code for the live page, or raise CannotCall.

        The caller has already agreed to a callback, and its cost is reserved here too, so we
        never make a call that we could not report.
        """
        job = Job(caller=caller, request=request)
        try:
            with self._lock:
                self._forget_old()
                self.policy.authorize(self.policy.gym_number, caller, True, ESTIMATED_USD)
                while self.store.has_code(job.code):
                    job.code = Job(caller, request).code
                self.jobs[job.id] = job
                self.store.started(job.id, job.code, job.kind, caller, request.model_dump_json())
        except DialRefused as refused:
            log.warning("Call refused for %s: %s", mask(caller), refused)
            raise CannotCall("I'm sorry, I can't make that call today.") from refused
        try:
            self.phone.dial(
                self.policy.gym_number, f"/voice/gym-call/{job.id}", f"/voice/gym-status/{job.id}"
            )
        except PhoneError as error:
            log.error("Call failed to start: %s", error)
            del self.jobs[job.id]
            self.store.forget(job.id)
            raise CannotCall(f"I'm sorry, I could not get through to {request.place}.") from error
        return job.code

    def _forget_old(self) -> None:
        """Codes last a day. After that a new call may get the same one."""
        oldest = time.time() - KEEP_S
        self.jobs = {id_: job for id_, job in self.jobs.items() if job.created > oldest}

    def answering(self) -> Job | None:
        """The call our practice number is picking up: the oldest one still ringing."""
        with self._lock:
            for job in self.jobs.values():
                if job.stage == "ringing" and not job.answered:
                    job.answered = True
                    return job
        return None

    def waiting_for(self, caller: str) -> Job | None:
        """The latest result this person has not heard yet, for when they ring us back."""
        if not is_us_number(caller):
            return None
        with self._lock:
            self._forget_old()
            mine = [j for j in self.jobs.values() if j.caller == caller and j.callback]
        return mine[-1] if mine and not mine[-1].delivered else None

    def view(self, code: str) -> dict | None:
        """What the live page shows for this code, during the call and for a day after it."""
        with self._lock:
            self._forget_old()
            job = next((j for j in self.jobs.values() if j.code == code), None)
        return live_view(job) if job else self.store.view(code)

    def call_over(self, job: Job) -> None:
        """Tell the caller, exactly once, whichever way the call ended."""
        first = job.first_name
        with self._lock:
            if job.callback:
                return
            if job.agent is None:
                place = job.request.place
                job.callback = (
                    f"Hi {first}. {place.capitalize()} did not pick up, so nothing has changed. "
                    "Please call me again later."
                )
            else:
                job.agent.dropped()
                job.callback = job.agent.callback()
        self._report(job)

    def recover(self) -> None:
        """Ring back anyone whose call was cut short because this server restarted."""
        for call_id, code, kind, caller, request in self.store.unfinished():
            try:
                errand = load(kind, request)
            except ValidationError:  # saved by an older version of this app
                log.error("Could not read call %s after the restart", call_id)
                self.store.forget(call_id)
                continue
            job = Job(caller=caller, request=errand, id=call_id, code=code)
            first = job.first_name
            job.callback = (
                f"Hi {first}. I had a technical problem during the call to {job.request.place}, "
                "so I can't confirm anything. Please call me again."
            )
            self.jobs[call_id] = job
            self._report(job)

    def _report(self, job: Job) -> None:
        self.store.finished(job.id, live_view(job))
        if not is_us_number(job.caller):
            return  # They were told to look at the live page.
        self.ring_back(job)

    def callback_missed(self, job: Job) -> bool:
        """Is one more try due? People miss calls, but nobody wants to be pestered."""
        with self._lock:
            due, job.rung_again = not (job.rung_again or job.delivered), True
        return due

    def ring_back(self, job: Job) -> None:
        self.policy.authorize(job.caller, job.caller, True, 0)
        try:
            self.phone.dial(
                job.caller, f"/voice/callback/{job.id}", f"/voice/callback-status/{job.id}"
            )
        except PhoneError as error:
            log.error("Callback to %s failed to start: %s", mask(job.caller), error)
