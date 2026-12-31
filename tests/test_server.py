"""Full phone flow against a stand-in for Twilio. No network, keys or cost."""

import json
import queue
import re
import threading
import time
import xml.etree.ElementTree as ET

import httpx
import pytest
import uvicorn
from test_intake import DETAILS, proposal
from twilio.request_validator import RequestValidator
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from hold_my_call.brain import RecordedBrain, Reply
from hold_my_call.calls import PhoneError, Switchboard
from hold_my_call.dialing import DialPolicy
from hold_my_call.offline import OfflineBrain
from hold_my_call.relay import Timing
from hold_my_call.server import Settings, create_app

HOST, TOKEN = "agent.example.test", "test-token"
AGENT, GYM, CALLER = "+15125550100", "+15125550101", "+12145550123"


class FakePhone:
    def __init__(self):
        self.dialed = queue.Queue()
        self.broken = False

    def dial(self, to, path, status_path):
        if self.broken:
            raise PhoneError("no route")
        self.dialed.put((to, path, status_path))


class Line:
    """One side of a call: the WebSocket Twilio opens to our server."""

    def __init__(self, ws):
        self.ws = ws

    def send(self, message):
        self.ws.send(json.dumps(message))

    def receive(self):
        """The next message. A turn spoken in several parts comes back as one."""
        words = ""
        while True:
            message = json.loads(self.ws.recv(timeout=10))
            if message["type"] != "text":
                return message
            words += message["token"]
            if message["last"]:
                return {"type": "text", "token": words.strip()}

    def close(self):
        self.ws.close()


class Twilio:
    """Signs requests the way Twilio does and joins two WebSockets into one phone call."""

    def __init__(self, port):
        self.port = port
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False)
        self.sign = RequestValidator(TOKEN).compute_signature

    def post(self, path, **form):
        signature = self.sign(f"https://{HOST}{path}", form)
        return self.http.post(path, data=form, headers={"X-Twilio-Signature": signature})

    def connect(self, twiml, sender):
        relay = ET.fromstring(twiml.text).find("Connect/ConversationRelay")
        path = relay.get("url").removeprefix(f"wss://{HOST}")
        signature = self.sign(relay.get("url"), {})
        line = self.open(path, signature)
        params = {p.get("name"): p.get("value") for p in relay.findall("Parameter")}
        line.send({"type": "setup", "from": sender, "customParameters": params})
        return line, relay.get("welcomeGreeting")

    def open(self, path, signature=""):
        headers = {"X-Twilio-Signature": signature}
        url = f"ws://127.0.0.1:{self.port}{path}"
        return Line(connect(url, additional_headers=headers, proxy=None, legacy=True))

    def bridge(self, agent_ws, gym_ws, gym_greeting):
        """Carry speech and key presses both ways until someone hangs up."""
        said = []
        ended = threading.Event()

        def carry(source, target):
            while True:
                try:
                    message = source.receive()
                    if message["type"] == "text":
                        said.append(message["token"])
                        target.send(prompt(message["token"]))
                    elif message["type"] == "sendDigits":
                        for digit in message["digits"]:
                            target.send({"type": "dtmf", "digit": digit})
                    elif message["type"] == "end":
                        break
                except ConnectionClosed:
                    break
            ended.set()

        # A menu reaches the other side as several sentences.
        for sentence in gym_greeting.split(". "):
            agent_ws.send(prompt(sentence))
        for pair in [(agent_ws, gym_ws), (gym_ws, agent_ws)]:
            threading.Thread(target=carry, args=pair, daemon=True).start()
        assert ended.wait(10), said
        # When one side hangs up, Twilio closes both.
        agent_ws.close()
        gym_ws.close()
        return said


def prompt(text):
    return {"type": "prompt", "voicePrompt": text, "lang": "en-US", "last": True}


@pytest.fixture
def world(request):
    phone = FakePhone()
    settings = Settings(
        public_host=HOST,
        account_sid="AC0",
        auth_token=TOKEN,
        agent_number=AGENT,
        gym_number=GYM,
        timing=Timing(
            quiet_s=0.05,
            mid_thought_s=0.1,
            still_talking_s=0.6,
            silence_s=2,
            words_per_s=100000,
        ),
    )
    switchboard = Switchboard(phone, DialPolicy(GYM))
    marker = request.node.get_closest_marker("brains")
    gym_brain = marker.args[0] if marker else OfflineBrain()
    brains = iter([RecordedBrain([proposal()]), gym_brain])
    app = create_app(settings, switchboard, lambda: next(brains))
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield Twilio(port), phone, switchboard
    server.should_exit = True
    thread.join(10)
    assert not thread.is_alive()


def ask_for_a_cancellation(twilio):
    twiml = twilio.post("/voice/incoming", From=CALLER, To=AGENT)
    ws, greeting = twilio.connect(twiml, CALLER)
    assert "AI assistant" in greeting
    ws.send(prompt(DETAILS))
    assert "may I call you back" in ws.receive()["token"]
    ws.send(prompt("Yes, that's right."))
    words = ws.receive()["token"]
    assert ws.receive() == {"type": "end"}
    ws.close()
    return words


def code_in(words):
    return re.search(r"enter ((?:\d ?){6})", words)[1].replace(" ", "")


def test_three_calls_end_to_end(world):
    twilio, phone, _ = world
    words = ask_for_a_cancellation(twilio)
    assert "calling the gym now" in words and "go to agent dot example dot test" in words
    live = f"/live/{code_in(words)}"
    assert twilio.http.get(live).json()["stage"] == "ringing"

    to, path, _ = phone.dialed.get(timeout=5)
    assert to == GYM
    agent_ws, _ = twilio.connect(twilio.post(path, CallStatus="in-progress"), AGENT)
    gym_ws, menu = twilio.connect(twilio.post("/voice/gym", From=AGENT, To=GYM), AGENT)
    said = twilio.bridge(agent_ws, gym_ws, menu)
    assert any("$49 exit fee" in line for line in said)

    to, path, _ = phone.dialed.get(timeout=5)
    assert to == CALLER
    spoken = twilio.post(path, CallStatus="in-progress").text
    assert "membership is cancelled" in spoken and "PW-5 8 2 1 3" in spoken
    assert phone.dialed.empty()

    page = twilio.http.get(live).json()
    assert page["stage"] == "finished" and "cancelled" in page["callback"]
    assert {"rep", "agent", "keys", "check"} == {event["who"] for event in page["events"]}
    shown = json.dumps(page, ensure_ascii=False)
    assert "44172093" not in shown and "4 4 1 7" not in shown and "•••093" in shown
    assert CALLER[2:] not in shown


def voices(twiml):
    return {node.get("voice") for node in ET.fromstring(twiml.text).iter() if node.get("voice")}


def test_agent_keeps_one_voice_and_the_gym_has_another(world):
    twilio, phone, _ = world
    intake = voices(twilio.post("/voice/incoming", From=CALLER))
    gym = voices(twilio.post("/voice/gym", From=AGENT))
    ask_for_a_cancellation(twilio)
    _, path, status = phone.dialed.get(timeout=5)
    gym_call = voices(twilio.post(path))
    twilio.post(status, CallStatus="no-answer")
    callback = voices(twilio.post(phone.dialed.get(timeout=5)[1]))
    assert len(intake) == 1 and gym_call == intake and gym.isdisjoint(intake)
    assert callback == {f"Google.{voice}" for voice in intake}


def test_twilio_decides_when_a_turn_ends(world):
    twilio, _, _ = world
    relay = ET.fromstring(twilio.post("/voice/incoming", From=CALLER).text)[0][0]
    assert relay.get("ttsProvider") == "Google"
    assert (relay.get("turnDetection"), relay.get("speechTimeout")) == ("true", "2000")
    assert Timing(turn_detection=False).for_twilio() == {
        "partialPrompts": "true",
        "speechTimeout": "600",
    }


def test_live_codes_cannot_be_guessed_quickly(world):
    twilio, _, _ = world
    page = twilio.http.get("/")
    assert twilio.http.get("/live").text == page.text
    assert "six-digit code" in page.text and "connect-src 'self'" in str(page.headers)
    answers = [twilio.http.get(f"/live/{n:06}").status_code for n in range(31)]
    assert answers == [404] * 30 + [429]


def test_gym_never_answers(world):
    twilio, phone, _ = world
    ask_for_a_cancellation(twilio)
    _, _, status = phone.dialed.get(timeout=5)
    for _ in range(2):  # Twilio may repeat itself; the member must get one callback
        assert twilio.post(status, CallStatus="no-answer").status_code == 204
    to, path, _ = phone.dialed.get(timeout=5)
    assert to == CALLER
    assert "did not pick up" in twilio.post(path).text
    assert phone.dialed.empty()


class SlowEcho:
    """Takes as long as Claude does, then repeats what it heard since it last spoke."""

    def __init__(self, delay_s):
        self.delay_s = delay_s

    def reply(self, system, tools, messages, on_text):
        time.sleep(self.delay_s)
        text = "Heard: " + messages[-1]["content"]
        on_text(text)
        return Reply(text=text)


@pytest.fixture
def gym_call(world):
    """The agent's side of a gym call. The test plays the rep."""
    twilio, phone, _ = world
    ask_for_a_cancellation(twilio)
    _, path, _ = phone.dialed.get(timeout=5)
    ws, _ = twilio.connect(twilio.post(path), AGENT)
    yield ws
    ws.close()


# How Twilio split the gym's menu and first line on the first real call.
PIECES = [
    "Thank you for calling Pinwheel Street Fitness Club.",
    "For class times, press 1.",
    "For membership and cancellations,",
    "press 2. For anything else, press 3.",
]


@pytest.mark.brains(SlowEcho(0.4))
def test_waits_while_the_rep_is_still_talking(gym_call):
    for piece in PIECES:
        gym_call.send({**prompt(piece[:9]), "last": False})
        time.sleep(0.2)  # longer than the agent waits after a finished line
        gym_call.send({**prompt(piece[:18]), "last": False})
        time.sleep(0.2)
        gym_call.send(prompt(piece))
    assert "press 3." in gym_call.receive()["token"]


@pytest.mark.brains(SlowEcho(0.4))
def test_stays_quiet_if_the_rep_goes_on_while_it_thinks(gym_call):
    for piece in PIECES:
        gym_call.send(prompt(piece))
        time.sleep(0.25)  # the agent has started to think, but has not spoken
    assert "press 3." in gym_call.receive()["token"]


@pytest.mark.brains(SlowEcho(0))
def test_an_unfinished_line_is_not_lost(gym_call):
    gym_call.send({**prompt("Can you hold"), "last": False})
    assert "Can you hold" in gym_call.receive()["token"]


def test_line_drops_during_the_gym_call(world):
    twilio, phone, _ = world
    ask_for_a_cancellation(twilio)
    _, path, _ = phone.dialed.get(timeout=5)
    ws, _ = twilio.connect(twilio.post(path), AGENT)
    ws.close()
    _, path, _ = phone.dialed.get(timeout=5)
    assert "could not confirm" in twilio.post(path).text


def test_dial_failure_is_told_to_the_caller(world):
    twilio, phone, _ = world
    phone.broken = True
    assert "could not get through" in ask_for_a_cancellation(twilio)


def test_unsigned_requests_are_refused(world):
    twilio, phone, _ = world
    assert twilio.http.post("/voice/incoming", data={"From": CALLER}).status_code == 403
    for path in ["/ws/intake", "/ws/gym", "/ws/gym-call"]:
        with pytest.raises(InvalidStatus):
            twilio.open(path)


def test_strangers_and_foreign_numbers(world):
    twilio, _, _ = world
    assert "<Reject" in twilio.post("/voice/gym", From=CALLER).text
    assert "only works from US" in twilio.post("/voice/incoming", From="+442071234567").text
    assert twilio.post("/voice/callback/unknown").status_code == 404
