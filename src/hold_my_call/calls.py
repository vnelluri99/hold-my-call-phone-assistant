"""Links the three calls: the member rings us, we ring the gym, then we ring the member back."""

import logging
import secrets
import threading
from dataclasses import dataclass, field
from typing import Protocol

from .agent import GymAgent, Request, callback_message
from .dialing import DialPolicy, DialRefused

log = logging.getLogger(__name__)

# Both ends of a 4-minute gym call plus a 1-minute callback, at Twilio's December 2026 US prices.
ESTIMATED_USD = 0.75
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


def mask(number: str) -> str:
    return f"***{number[-4:]}"


class Switchboard:
    """Keeps jobs in memory, so a restart forgets calls in progress."""

    def __init__(self, phone: Phone, policy: DialPolicy):
        self.phone = phone
        self.policy = policy
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, caller: str, request: Request) -> str | None:
        """Ring the gym. Returns None, or a sentence for the member saying why not.

        The caller has already agreed to a callback, and its cost is reserved here too, so we
        never make a gym call that we could not report.
        """
        job = Job(caller=caller, request=request)
        try:
            with self._lock:
                self.policy.authorize(self.policy.gym_number, caller, True, ESTIMATED_USD)
                self.jobs[job.id] = job
        except DialRefused as refused:
            log.warning("Gym call refused for %s: %s", mask(caller), refused)
            return "I'm sorry, I can't make that call today."
        try:
            self.phone.dial(
                self.policy.gym_number, f"/voice/gym-call/{job.id}", f"/voice/gym-status/{job.id}"
            )
        except PhoneError as error:
            log.error("Gym call failed to start: %s", error)
            return "I'm sorry, I could not get through to the gym."
        return None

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
