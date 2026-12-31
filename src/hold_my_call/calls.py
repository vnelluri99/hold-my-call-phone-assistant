"""Links the three calls: the member rings us, we ring the gym, then we ring the member back."""

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from .agent import GymAgent, Request, callback_message
from .dialing import DialPolicy, DialRefused
from .intake import CannotCall

log = logging.getLogger(__name__)

# Both ends of a 4-minute gym call plus a 1-minute callback, at Twilio's December 2026 US prices.
ESTIMATED_USD = 0.75
LIVE_PAGE_S = 24 * 3600
NO_ANSWER = "The gym did not pick up, so nothing has changed. Please call me again later."


class Phone(Protocol):
    def dial(self, to: str, path: str, status_path: str) -> None:
        """Ring a number. Once answered, Twilio asks `path` what to do."""


class PhoneError(Exception):
    pass


@dataclass
class Job:
    caller: str
    request: Request
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    agent: GymAgent | None = None
    callback: str = ""
    code: str = field(default_factory=lambda: f"{secrets.randbelow(10**6):06}")
    created: float = field(default_factory=time.time)

    @property
    def stage(self) -> str:
        if self.callback:
            return "finished"
        return "talking" if self.agent else "ringing"


def mask(number: str) -> str:
    return f"***{number[-4:]}"


class Switchboard:
    """Keeps jobs in memory, so a restart forgets calls in progress."""

    def __init__(self, phone: Phone, policy: DialPolicy):
        self.phone = phone
        self.policy = policy
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, caller: str, request: Request) -> str:
        """Ring the gym and return the code for the live page, or raise CannotCall.

        The caller has already agreed to a callback, and its cost is reserved here too, so we
        never make a gym call that we could not report.
        """
        job = Job(caller=caller, request=request)
        try:
            with self._lock:
                self.policy.authorize(self.policy.gym_number, caller, True, ESTIMATED_USD)
                while self.by_code(job.code):
                    job.code = Job(caller, request).code
                self.jobs[job.id] = job
        except DialRefused as refused:
            log.warning("Gym call refused for %s: %s", mask(caller), refused)
            raise CannotCall("I'm sorry, I can't make that call today.") from refused
        try:
            self.phone.dial(
                self.policy.gym_number, f"/voice/gym-call/{job.id}", f"/voice/gym-status/{job.id}"
            )
        except PhoneError as error:
            log.error("Gym call failed to start: %s", error)
            raise CannotCall("I'm sorry, I could not get through to the gym.") from error
        return job.code

    def by_code(self, code: str) -> Job | None:
        oldest = time.time() - LIVE_PAGE_S
        return next((j for j in self.jobs.values() if j.code == code and j.created > oldest), None)

    def gym_call_over(self, job: Job) -> None:
        """Ring the member back, exactly once, whichever way the gym call ended."""
        with self._lock:
            if job.callback:
                return
            if job.agent is None:
                name = job.request.member_name.split()[0]
                job.callback = f"Hi {name}. {NO_ANSWER}"
            else:
                job.agent.dropped()
                job.callback = callback_message(job.agent)
            self.policy.authorize(job.caller, job.caller, True, 0)
        try:
            self.phone.dial(
                job.caller, f"/voice/callback/{job.id}", f"/voice/callback-status/{job.id}"
            )
        except PhoneError as error:
            log.error("Callback to %s failed to start: %s", mask(job.caller), error)
