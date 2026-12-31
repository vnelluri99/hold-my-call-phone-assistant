"""The web server Twilio talks to. Every request must carry a valid Twilio signature."""

import asyncio
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from twilio.base.exceptions import TwilioException
from twilio.request_validator import RequestValidator
from twilio.rest import Client
from twilio.twiml.voice_response import Connect, VoiceResponse

from .agent import GymAgent
from .brain import Brain, ClaudeBrain
from .calls import Job, PhoneError, Switchboard, mask
from .dialing import DialPolicy, is_us_number
from .gym import MENU, MockGym
from .intake import GREETING, IntakeAgent
from .live import LIVE_PAGE, PAGE_HEADERS, GuessLimit, live_view
from .relay import AgentParty, GymParty, Timing, receive_setup, run_call
from .scenarios import SCENARIOS
from .speech import for_voice, spoken_address

log = logging.getLogger(__name__)

FAILED_CALL = {"busy", "failed", "no-answer", "canceled"}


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
    timing: Timing = field(default_factory=Timing)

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
            timing=Timing(turn_detection=os.environ.get("TURN_DETECTION", "1") != "0"),
        )


class TwilioPhone:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._client = Client(settings.account_sid, settings.auth_token)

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
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    validator = RequestValidator(settings.auth_token)
    card = next(s.card for s in SCENARIOS if s.name == settings.situation)

    guesses = GuessLimit()

    async def signed_form(request: Request) -> dict[str, str]:
        form = {key: str(value) for key, value in (await request.form()).items()}
        url = f"https://{settings.public_host}{request.url.path}"
        if not validator.validate(url, form, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403)
        return form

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
        path: str, voice: str, greeting: str | None = None, job: Job | None = None, **options
    ) -> Response:
        connect = Connect()
        element = connect.conversation_relay(
            url=f"wss://{settings.public_host}{path}",
            welcome_greeting=greeting,
            tts_provider="Google",
            voice=voice,
            **settings.timing.for_twilio(),
            **options,
        )
        if job:
            element.parameter(name="job", value=job.id)
        response = VoiceResponse()
        response.append(connect)
        return xml(response)

    def say(response: VoiceResponse, words: str) -> None:
        # <Say> wants the provider in front of the voice name. Conversation Relay does not.
        response.say(words, voice=f"Google.{settings.agent_voice}")

    def xml(response: VoiceResponse) -> Response:
        return Response(str(response), media_type="text/xml")

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/voice/incoming")
    def incoming(form: Form) -> Response:
        if not is_us_number(form.get("From", "")):
            response = VoiceResponse()
            say(response, "Sorry, this demo only works from US phone numbers. Goodbye.")
            return xml(response)
        return relay("/ws/intake", settings.agent_voice, GREETING)

    @app.post("/voice/gym")
    def gym(form: Form) -> Response:
        if form.get("From") != settings.agent_number:
            response = VoiceResponse()
            response.reject()  # Only our own agent may ring the mock gym. Rejecting is free.
            return xml(response)
        return relay("/ws/gym", settings.gym_voice, MENU, dtmf_detection=True)

    @app.post("/voice/gym-call/{job_id}")
    def gym_call(job_id: str, form: Form) -> Response:
        return relay("/ws/gym-call", settings.agent_voice, job=find(job_id))

    @app.post("/voice/callback/{job_id}")
    def callback(job_id: str, form: Form) -> Response:
        message = for_voice(find(job_id).callback)
        response = VoiceResponse()
        response.pause(length=1)
        say(response, f"This is Hold My Call, your AI assistant. {message}")
        response.pause(length=1)
        say(response, f"Once more. {message} Goodbye.")
        return xml(response)

    @app.post("/voice/gym-status/{job_id}")
    def gym_status(job_id: str, form: Form) -> Response:
        job = find(job_id)
        # Once the agent has joined, its WebSocket reports the end of the call instead.
        if form.get("CallStatus") in FAILED_CALL | {"completed"} and job.agent is None:
            switchboard.gym_call_over(job)
        return Response(status_code=204)

    @app.post("/voice/callback-status/{job_id}")
    def callback_status(job_id: str, form: Form) -> Response:
        if form.get("CallStatus") in FAILED_CALL:
            log.warning("Callback to %s: %s", mask(find(job_id).caller), form["CallStatus"])
        return Response(status_code=204)

    @app.get("/")  # short enough to say on the phone
    @app.get("/live")
    def live_page() -> Response:
        return Response(LIVE_PAGE, media_type="text/html", headers=PAGE_HEADERS)

    @app.get("/live/{code}")
    def live_call(code: str, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        guesses.check()
        job = switchboard.by_code(code)
        if job is None:
            guesses.wrong()
            raise HTTPException(404)
        return live_view(job)

    @app.websocket("/ws/intake")
    async def intake_ws(ws: WebSocket) -> None:
        if (setup := await accept(ws)) is None:
            return
        caller = setup["from"]
        agent = IntakeAgent(
            new_brain(),
            lambda request: switchboard.start(caller, request),
            spoken_address(settings.public_host),
        )
        try:
            await run_call(ws, AgentParty(agent), settings.timing, GREETING)
        finally:
            log.info("Claude on the first call: %s", agent.usage)

    @app.websocket("/ws/gym")
    async def gym_ws(ws: WebSocket) -> None:
        if await accept(ws) is None:
            return
        # The gym never prompts a silent caller.
        timing = Timing(**{**vars(settings.timing), "silence_s": settings.timing.max_call_s})
        await run_call(ws, GymParty(MockGym(card)), timing, MENU)

    @app.websocket("/ws/gym-call")
    async def gym_call_ws(ws: WebSocket) -> None:
        if (setup := await accept(ws)) is None:
            return
        job = switchboard.jobs.get(setup.get("customParameters", {}).get("job", ""))
        if job is None or job.agent is not None:
            await ws.close(1008)
            return
        job.agent = GymAgent(job.request, new_brain())
        try:
            await run_call(ws, AgentParty(job.agent), settings.timing)
        finally:
            log.info("Claude on the gym call: %s", job.agent.usage)
            await asyncio.to_thread(switchboard.gym_call_over, job)

    return app


def app_from_env() -> FastAPI:
    settings = Settings.from_env()
    logging.basicConfig(level=logging.INFO)
    policy = DialPolicy(
        settings.gym_number,
        max_calls_per_person=settings.max_calls_per_person,
        daily_cap_usd=settings.daily_cap_usd,
    )
    # One client for every call, so later calls reuse an open connection to Claude.
    brain = ClaudeBrain(settings.model)
    return create_app(settings, Switchboard(TwilioPhone(settings), policy), lambda: brain)
