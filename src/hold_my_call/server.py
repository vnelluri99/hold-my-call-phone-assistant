"""The web server Twilio talks to. Every request must carry a valid Twilio signature."""

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response, WebSocket
from twilio.base.exceptions import TwilioException
from twilio.http.http_client import TwilioHttpClient
from twilio.request_validator import RequestValidator
from twilio.rest import Client
from twilio.twiml.voice_response import Connect, VoiceResponse

from .brain import Brain, ClaudeBrain
from .callback import CallbackAgent, opening, opening_when_they_ring
from .calls import FIRST_CALL_USD, Job, PhoneError, Switchboard, mask
from .dialing import DialPolicy, DialRefused, is_us_number
from .errand import NAME
from .errands import agent_for, business_for
from .follow_up import FollowUpAgent
from .intake import IntakeAgent, greeting
from .live import LIVE_PAGE, PAGE_HEADERS, GuessLimit, sample_view
from .relay import AgentParty, GymParty, Timing, receive_setup, run_call
from .speech import spoken_address
from .store import Store

log = logging.getLogger(__name__)

# Words that phone lines garble, for Twilio to listen for.
HINTS = (
    f"{NAME}, Hold My Call, demo, gym membership, member number, cancel, confirmation number, "
    "free month, exit fee, table for two, deposit, plumber, leaking, no fee, no deposit, "
    "Pinwheel Street, Olive Lantern, Cedar Street Plumbing, doctor, dentist, appointment, "
    "new patient, pickup order, margherita, Corner Slice, Maple Family Clinic, Bright Street Dental"
)
LIMIT_REACHED = "Sorry, this demo has reached its limit for today. Please try again tomorrow."

FAILED_CALL = {"busy", "failed", "no-answer", "canceled"}
TWILIO_TIMEOUT_S = 10
MISSED_CALL = {"busy", "no-answer"}


@dataclass
class Settings:
    public_host: str
    account_sid: str
    auth_token: str
    agent_number: str
    gym_number: str
    daily_cap_usd: float = 5.0
    max_calls_per_person: int = 3
    model: str = "claude-opus-5-6"
    situation: str = "sales_pitch"
    # Google voices. The agent has one voice on all its calls, and the gym has another.
    agent_voice: str = "en-US-Chirp3-HD-Aoede"
    gym_voice: str = "en-US-Chirp3-HD-Charon"
    ring_again_s: float = 60.0  # after a callback nobody answered
    timing: Timing = field(default_factory=Timing)
    database: str = "hold_my_call.db"
    # "Friday" and "today" mean the caller's, not the server's.
    time_zone: str = "America/Chicago"

    @classmethod
    def from_env(cls) -> "Settings":
        names = {
            "public_host": "PUBLIC_HOST",
            "account_sid": "TWILIO_ACCOUNT_SID",
            "auth_token": "TWILIO_AUTH_TOKEN",
            "agent_number": "AGENT_NUMBER",
            "gym_number": "GYM_NUMBER",
        }
        missing = [env for env in names.values() if not os.environ.get(env)]
        if missing:
            raise SystemExit(f"Set these environment variables first: {', '.join(missing)}")
        return cls(
            **{key: os.environ[env] for key, env in names.items()},
            daily_cap_usd=float(os.environ.get("DAILY_CAP_USD", "5")),
            max_calls_per_person=int(os.environ.get("MAX_CALLS_PER_PERSON", "3")),
            model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-6"),
            situation=os.environ.get("GYM_SITUATION", "sales_pitch"),
            agent_voice=os.environ.get("AGENT_VOICE", cls.agent_voice),
            gym_voice=os.environ.get("GYM_VOICE", cls.gym_voice),
            database=os.environ.get("DATABASE", cls.database),
            time_zone=os.environ.get("TIME_ZONE", cls.time_zone),
            timing=Timing(turn_detection=os.environ.get("TURN_DETECTION", "1") != "0"),
        )


def twilio_client(settings: Settings) -> Client:
    # Without a time limit, a stuck request would leave someone on the phone in silence.
    http = TwilioHttpClient(timeout=TWILIO_TIMEOUT_S)
    return Client(settings.account_sid, settings.auth_token, http_client=http)


class TwilioPhone:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._client = twilio_client(settings)

    def dial(self, to: str, path: str, status_path: str) -> None:
        base = f"https://{self._settings.public_host}"
        try:
            self._client.calls.create(
                to=to,
                from_=self._settings.agent_number,
                url=base + path,
                status_callback=base + status_path,
                timeout=25,
                time_limit=int(self._settings.timing.max_call_s) + 30,
            )
        except (TwilioException, OSError) as error:
            raise PhoneError(str(error)) from error


def create_app(
    settings: Settings, switchboard: Switchboard, new_brain: Callable[[], Brain]
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await asyncio.to_thread(switchboard.recover)
        yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    validator = RequestValidator(settings.auth_token)
    business_for("gym", settings.situation)  # fail now, not mid-call, if it does not exist
    sample = sample_view()

    guesses = GuessLimit()

    async def signed_form(request: Request) -> dict[str, str]:
        form = {key: str(value) for key, value in (await request.form()).items()}
        url = f"https://{settings.public_host}{request.url.path}"
        if not validator.validate(url, form, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403)
        return form

    def local_now() -> datetime:
        return datetime.now(ZoneInfo(settings.time_zone))

    Form = Annotated[dict[str, str], Depends(signed_form)]

    def find(job_id: str) -> Job:
        job = switchboard.jobs.get(job_id)
        if job is None:
            raise HTTPException(404)
        return job

    async def accept(ws: WebSocket) -> dict | None:
        """Accept a signed WebSocket and return Twilio's setup message."""
        signature = ws.headers.get("X-Twilio-Signature", "")
        # Twilio's docs do not say which scheme it signs for WebSockets, so allow both.
        urls = [f"{scheme}://{settings.public_host}{ws.url.path}" for scheme in ("wss", "https")]
        if not any(validator.validate(url, {}, signature) for url in urls):
            await ws.close(1008)
            return None
        await ws.accept()
        return await receive_setup(ws)

    def relay(
        path: str,
        voice: str,
        greeting: str | None = None,
        sent: dict | None = None,
        pause: int = 0,
        **options,
    ) -> Response:
        connect = Connect()
        element = connect.conversation_relay(
            url=f"wss://{settings.public_host}{path}",
            welcome_greeting=greeting,
            tts_provider="Google",
            voice=voice,
            hints=HINTS,
            # "Uh-huh" is not an interruption, and neither is our own voice on a speakerphone.
            ignore_backchannel=True,
            echoPromptFiltering="true",
            **settings.timing.for_twilio(),
            **options,
        )
        for name, value in (sent or {}).items():
            element.parameter(name=name, value=value)
        response = VoiceResponse()
        if pause:
            response.pause(length=pause)
        response.append(connect)
        return xml(response)

    def call_back(job: Job, first_words: Callable[[str], str], pause: int = 0, **sent) -> Response:
        return relay(
            "/ws/callback",
            settings.agent_voice,
            first_words(job.first_name),
            sent={"job": job.id, **sent},
            pause=pause,
            # Their "Hello?" must not cut off the question.
            welcome_greeting_interruptible="none",
        )

    def say(response: VoiceResponse, words: str) -> None:
        # <Say> wants the provider in front of the voice name. Conversation Relay does not.
        response.say(words, voice=f"Google.{settings.agent_voice}")

    def xml(response: VoiceResponse) -> Response:
        return Response(str(response), media_type="text/xml")

    async def ring_later(job: Job) -> None:
        await asyncio.sleep(settings.ring_again_s)
        if job.delivered:  # they rang us first
            return
        await asyncio.to_thread(switchboard.ring_back, job)

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/voice/incoming")
    def incoming(form: Form) -> Response:
        caller = form.get("From", "")
        try:
            switchboard.policy.take_call(caller, FIRST_CALL_USD)
        except DialRefused as refused:
            log.warning("First call from %s refused: %s", mask(caller), refused)
            response = VoiceResponse()
            say(response, LIMIT_REACHED)
            return xml(response)
        if job := switchboard.waiting_for(caller):
            return call_back(job, opening_when_they_ring, they_rang="yes")
        return relay("/ws/intake", settings.agent_voice, greeting(local_now()))

    @app.post("/voice/gym")
    def gym(form: Form) -> Response:
        if form.get("From") != settings.agent_number:
            response = VoiceResponse()
            response.reject()  # Only our own agent may ring the mock gym. Rejecting is free.
            return xml(response)
        job = switchboard.answering()
        kind = job.kind if job else "gym"
        greeting = business_for(kind, settings.situation).answer()
        return relay(
            "/ws/gym", settings.gym_voice, greeting, sent={"kind": kind}, dtmf_detection=True
        )

    @app.post("/voice/gym-call/{job_id}")
    def gym_call(job_id: str, form: Form) -> Response:
        return relay("/ws/gym-call", settings.agent_voice, sent={"job": find(job_id).id})

    @app.post("/voice/callback/{job_id}")
    def callback(job_id: str, form: Form) -> Response:
        return call_back(find(job_id), opening, pause=1)

    @app.post("/voice/gym-status/{job_id}")
    def gym_status(job_id: str, form: Form) -> Response:
        job = find(job_id)
        # Once the agent has joined, its WebSocket reports the end of the call instead.
        if form.get("CallStatus") in FAILED_CALL | {"completed"} and job.agent is None:
            switchboard.call_over(job)
        return Response(status_code=204)

    @app.post("/voice/callback-status/{job_id}")
    def callback_status(job_id: str, form: Form, later: BackgroundTasks) -> Response:
        job, status = find(job_id), form.get("CallStatus")
        if status in FAILED_CALL:
            log.warning("Callback to %s: %s", mask(job.caller), status)
        if status in MISSED_CALL and switchboard.callback_missed(job):
            later.add_task(ring_later, job)
        return Response(status_code=204)

    @app.get("/")  # short enough to say on the phone
    @app.get("/live")
    def live_page() -> Response:
        return Response(LIVE_PAGE, media_type="text/html", headers=PAGE_HEADERS)

    @app.get("/live/sample")
    def live_sample() -> dict:
        return sample

    @app.get("/live/{code}")
    def live_call(code: str, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        guesses.check()
        shown = switchboard.view(code)
        if shown is None:
            guesses.wrong()
            raise HTTPException(404)
        return shown

    @app.websocket("/ws/intake")
    async def intake_ws(ws: WebSocket) -> None:
        if (setup := await accept(ws)) is None:
            return
        caller = setup.get("from", "")
        agent = IntakeAgent(
            new_brain(),
            lambda request: switchboard.start(caller, request),
            spoken_address(settings.public_host),
            can_call_back=is_us_number(caller),
            now=local_now,
        )
        try:
            timing = replace(settings.timing, max_call_s=settings.timing.first_call_s)
            await run_call(ws, AgentParty(agent), timing, greeting(local_now()))
        finally:
            log.info("Claude on the first call: %s", agent.usage)

    @app.websocket("/ws/callback")
    async def callback_ws(ws: WebSocket) -> None:
        if (setup := await accept(ws)) is None:
            return
        job = switchboard.jobs.get(setup.get("customParameters", {}).get("job", ""))
        if job is None or not job.callback:
            await ws.close(1008)
            return

        def done() -> None:
            job.delivered = True

        def follow_up() -> FollowUpAgent:
            return FollowUpAgent(
                job.agent,
                new_brain(),
                lambda request: switchboard.start(job.caller, request),
                spoken_address(settings.public_host),
                now=local_now,
            )

        they_rang = setup["customParameters"].get("they_rang") == "yes"
        agent = CallbackAgent(
            job.request.name,
            job.callback,
            told=done,
            # Someone else on this phone may want an errand of their own next time they ring.
            refused=done if they_rang else lambda: None,
            follow_up=follow_up if job.can_retry else None,
        )
        try:
            await run_call(ws, AgentParty(agent), settings.timing, opening(job.first_name))
        finally:
            log.info("Claude on the callback: %s", agent.usage)

    @app.websocket("/ws/gym")
    async def gym_ws(ws: WebSocket) -> None:
        if (setup := await accept(ws)) is None:
            return
        kind = setup.get("customParameters", {}).get("kind", "gym")
        business = business_for(kind, settings.situation)
        # A business never prompts a silent caller.
        timing = replace(settings.timing, silence_s=settings.timing.max_call_s)
        await run_call(ws, GymParty(business), timing, business.answer())

    @app.websocket("/ws/gym-call")
    async def gym_call_ws(ws: WebSocket) -> None:
        if (setup := await accept(ws)) is None:
            return
        job = switchboard.jobs.get(setup.get("customParameters", {}).get("job", ""))
        if job is None or job.agent is not None:
            await ws.close(1008)
            return
        job.agent = agent_for(job.request, new_brain())
        try:
            await run_call(ws, AgentParty(job.agent), settings.timing)
        finally:
            log.info("Claude on the outgoing call: %s", job.agent.usage)
            await asyncio.to_thread(switchboard.call_over, job)

    return app


def app_from_env() -> FastAPI:
    settings = Settings.from_env()
    logging.basicConfig(level=logging.INFO)
    for chatty in ("twilio.http_client", "httpx2", "httpx"):
        logging.getLogger(chatty).setLevel(logging.WARNING)
    store = Store(settings.database)
    policy = DialPolicy(
        settings.gym_number,
        ledger=store,
        max_calls_per_person=settings.max_calls_per_person,
        daily_cap_usd=settings.daily_cap_usd,
    )
    # One client for every call, so later calls reuse an open connection to Claude.
    brain = ClaudeBrain(settings.model)
    return create_app(settings, Switchboard(TwilioPhone(settings), policy, store), lambda: brain)
