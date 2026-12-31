"""Full phone flow against a stand-in for Twilio. No network, keys or cost."""

import json
import queue
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import httpx
import pytest
import uvicorn
from test_intake import DETAILS, HUNGRY, WANTED, booking, order, proposal
from twilio.request_validator import RequestValidator
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from hold_my_call.brain import RecordedBrain, Reply
from hold_my_call.calls import PhoneError, Switchboard
from hold_my_call.dialing import DialPolicy
from hold_my_call.errands import sample
from hold_my_call.live import view
from hold_my_call.offline import OfflineBrain
from hold_my_call.relay import Timing
from hold_my_call.server import Settings, create_app
from hold_my_call.store import Store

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
            **(limits.kwargs if (limits := request.node.get_closest_marker("timing")) else {}),
        ),
        ring_again_s=0,
    )
    switchboard = Switchboard(phone, DialPolicy(GYM))
    marker = request.node.get_closest_marker("brains")
    gym_brain = marker.args[0] if marker else OfflineBrain()
    first = request.node.get_closest_marker("first_call")
    again = request.node.get_closest_marker("second_call")
    brains = [RecordedBrain([first.args[0] if first else proposal()]), gym_brain]
    if again:
        brains += [RecordedBrain([again.args[0]]), OfflineBrain()]
    brains = iter(brains)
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


def ask_for_a_cancellation(twilio, details=DETAILS, caller=CALLER):
    twiml = twilio.post("/voice/incoming", From=caller, To=AGENT)
    ws, greeting = twilio.connect(twiml, caller)
    assert "AI assistant" in greeting
    ws.send(prompt(details))
    assert "Is that right" in ws.receive()["token"]
    ws.send(prompt("Yes, that's right."))
    words = ws.receive()["token"]
    assert ws.receive() == {"type": "end"}
    ws.close()
    return words


def code_in(words):
    return re.search(r"enter ((?:\d ?){6})", words)[1].replace(" ", "")


def take_the_callback(twilio, path, answer="Yes, this is Robin."):
    """Pick up the callback and say who we are. Returns the line, still open, and what we heard."""
    ws, asked = twilio.connect(twilio.post(path, CallStatus="in-progress"), AGENT)
    assert asked.endswith("Am I speaking with Robin?") and "book" not in asked
    ws.send(prompt(answer))
    return ws, ws.receive()["token"]


def hear_the_callback(twilio, path):
    ws, words = take_the_callback(twilio, path)
    ws.close()
    return words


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
    spoken = hear_the_callback(twilio, path)
    assert "membership is cancelled" in spoken and "PW-5 8 2 1 3" in spoken
    assert phone.dialed.empty()

    page = twilio.http.get(live).json()
    assert page["stage"] == "finished" and "cancelled" in page["callback"]
    assert {"rep", "agent", "keys", "check"} == {event["who"] for event in page["events"]}
    shown = json.dumps(page, ensure_ascii=False)
    assert "44172093" not in shown and "4 4 1 7" not in shown and "•••093" in shown
    assert CALLER[2:] not in shown
    assert "Vale" not in shown and "58213" not in shown and "•••213" in shown


NEXT_WEEK = {"day": (date.today() + timedelta(days=7)).isoformat()}


@pytest.mark.first_call(booking(**NEXT_WEEK))
def test_a_table_is_booked_end_to_end(world):
    twilio, phone, _ = world
    words = ask_for_a_cancellation(twilio, WANTED)
    assert "calling the restaurant now" in words
    _, path, _ = phone.dialed.get(timeout=5)
    gym_ws, greeting = twilio.connect(twilio.post("/voice/gym", From=AGENT, To=GYM), AGENT)
    assert "Olive Lantern" in greeting
    agent_ws, _ = twilio.connect(twilio.post(path), AGENT)
    said = twilio.bridge(agent_ws, gym_ws, greeting)
    assert any("$5 deposit per person" in line for line in said)
    _, path, _ = phone.dialed.get(timeout=5)
    assert "table for 4 people is booked" in hear_the_callback(twilio, path)
    page = twilio.http.get(f"/live/{code_in(words)}").json()
    assert page["place"] == "Restaurant" and "$20" in page["callback"]
    assert page["typical_wait_s"] is not None


@pytest.mark.first_call(booking(**NEXT_WEEK, max_usd=0))
@pytest.mark.second_call(booking(**NEXT_WEEK, max_usd=20))
def test_a_failed_booking_can_be_changed_on_the_callback(world):
    twilio, phone, switchboard = world
    ask_for_a_cancellation(twilio, WANTED)
    _, path = finish_the_call(twilio, phone)
    twiml = ET.fromstring(twilio.post(path).text)
    relay = twiml.find("Connect/ConversationRelay")
    assert twiml[0].tag == "Pause" and relay.get("welcomeGreetingInterruptible") == "none"
    ws, news = take_the_callback(twilio, path)
    assert (
        news.startswith("Thank you, Robin.")
        and "did not get a booking" in news
        and "agree to a deposit" in news
    )
    ws.send(prompt("I'll pay the deposit."))
    assert "deposit up to $20" in ws.receive()["token"]
    ws.send(prompt("Yes, that's right."))
    words = ws.receive()["token"]
    assert "calling the restaurant now" in words and ws.receive() == {"type": "end"}
    ws.close()

    _, path = finish_the_call(twilio, phone)  # the second call, to the same person
    ws, news = take_the_callback(twilio, path)
    assert "table for 4 people is booked" in news and "What should I change" not in news
    ws.send(prompt("No, thank you."))
    assert "Goodbye" in ws.receive()["token"] and ws.receive() == {"type": "end"}
    ws.close()
    page = twilio.http.get(f"/live/{code_in(words)}").json()
    assert page["stage"] == "finished" and page["limits"]["Highest deposit"] == "$20"
    assert len({job.caller for job in switchboard.jobs.values()}) == 1
    assert phone.dialed.empty()


def finish_the_call(twilio, phone):
    """Join both ends of the outgoing call. Returns what was said and the callback."""
    _, path, _ = phone.dialed.get(timeout=5)
    business_ws, greeting = twilio.connect(twilio.post("/voice/gym", From=AGENT, To=GYM), AGENT)
    agent_ws, _ = twilio.connect(twilio.post(path), AGENT)
    said = [greeting, *twilio.bridge(agent_ws, business_ws, greeting)]
    _, path, _ = phone.dialed.get(timeout=5)
    return " ".join(said), path


@pytest.mark.first_call(order(**NEXT_WEEK))
def test_food_is_ordered_end_to_end(world):
    twilio, phone, _ = world
    words = ask_for_a_cancellation(twilio, HUNGRY)
    said, path = finish_the_call(twilio, phone)
    callback = hear_the_callback(twilio, path)
    assert "Corner Slice" in said and "garlic bread" in said
    assert "2 margherita pizzas and 1 caesar salad" in callback and "$33" in callback
    page = twilio.http.get(f"/live/{code_in(words)}").json()
    assert page["limits"]["Swaps"] == "Must refuse" and "$33" in page["callback"]


CHECKUP = {"kind": "doctor", "problem": "a sore knee", "earliest": "09:00", "latest": "12:00"}


@pytest.mark.first_call(booking(**NEXT_WEEK, **CHECKUP))
def test_a_doctor_is_booked_and_the_reason_stays_private(world):
    twilio, phone, switchboard = world
    words = ask_for_a_cancellation(twilio, WANTED)
    said, path = finish_the_call(twilio, phone)
    # Whoever picks up learns nothing until they say who they are.
    ws, asked = take_the_callback(twilio, path, "Who is this?")
    assert "only for Robin" in asked and "doctor" not in asked
    ws.send(prompt("Yes, it's me."))
    assert (
        "Maple Family Clinic" in said
        and "doctor's appointment is booked" in (ws.receive()["token"])
    )
    ws.close()
    job = next(iter(switchboard.jobs.values()))
    job.agent.events[0].text += " It is about a sore knee."
    page = json.dumps(twilio.http.get(f"/live/{code_in(words)}").json())
    assert "sore knee" not in page and "(private)" in page


ABROAD = "+442071234567"


def test_a_caller_abroad_gets_the_result_on_the_page(world):
    twilio, phone, _ = world
    words = ask_for_a_cancellation(twilio, caller=ABROAD)
    _, _, status = phone.dialed.get(timeout=5)
    twilio.post(status, CallStatus="no-answer")
    page = twilio.http.get(f"/live/{code_in(words)}").json()
    assert page["stage"] == "finished" and "did not pick up" in page["callback"]
    assert phone.dialed.empty()


def test_a_restart_keeps_results_and_reports_lost_calls(tmp_path):
    path, phone = str(tmp_path / "calls.db"), FakePhone()
    before = Switchboard(phone, DialPolicy(GYM), Store(path))
    done = before.start(CALLER, sample("gym", date.today()))
    lost = before.start(CALLER, sample("plumber", date.today()))
    before.call_over(next(job for job in before.jobs.values() if job.code == done))
    while not phone.dialed.empty():
        phone.dialed.get()

    after = Switchboard(phone, DialPolicy(GYM), Store(path))
    after.recover()
    assert after.view(done)["callback"] == before.view(done)["callback"]
    to, callback, _ = phone.dialed.get(timeout=5)
    assert to == CALLER and phone.dialed.empty()
    assert "can't confirm anything" in after.jobs[callback.split("/")[-1]].callback
    assert "can't confirm anything" in after.view(lost)["callback"]
    Switchboard(phone, DialPolicy(GYM), Store(path)).recover()
    assert phone.dialed.empty()
    assert CALLER.encode() not in (tmp_path / "calls.db").read_bytes()


def test_a_restart_long_after_a_lost_call_rings_nobody(tmp_path, monkeypatch):
    path, phone = str(tmp_path / "calls.db"), FakePhone()
    Switchboard(phone, DialPolicy(GYM), Store(path)).start(CALLER, sample("gym", date.today()))
    phone.dialed.get()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 2 * 3600)
    Switchboard(phone, DialPolicy(GYM), Store(path)).recover()
    assert phone.dialed.empty()


def test_a_request_saved_by_an_older_version_does_not_stop_the_server(tmp_path):
    phone, store = FakePhone(), Store(str(tmp_path / "calls.db"))
    store.started("old", "123456", "plumber", CALLER, "{}")
    Switchboard(phone, DialPolicy(GYM), store).recover()
    assert phone.dialed.empty() and store.unfinished() == []


def test_codes_stop_working_after_a_day(monkeypatch):
    board = Switchboard(FakePhone(), DialPolicy(GYM))
    code = board.start(CALLER, sample("gym", date.today()))
    assert board.view(code)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 25 * 3600)
    assert board.view(code) is None and board.jobs == {}


def test_a_missed_callback_is_tried_once_more(world):
    twilio, phone, _ = world
    ask_for_a_cancellation(twilio)
    _, _, status = phone.dialed.get(timeout=5)
    twilio.post(status, CallStatus="no-answer")
    first = phone.dialed.get(timeout=5)
    twilio.post(first[2], CallStatus="no-answer")
    assert phone.dialed.get(timeout=5) == first
    twilio.post(first[2], CallStatus="busy")
    time.sleep(0.2)
    assert phone.dialed.empty()


@pytest.mark.timing(first_call_s=0.5)
def test_a_first_call_that_runs_out_of_time_says_so(world):
    twilio, phone, _ = world
    ws, _ = twilio.connect(twilio.post("/voice/incoming", From=CALLER, To=AGENT), CALLER)
    assert "run out of time" in ws.receive()["token"]
    assert ws.receive()["type"] == "end" and phone.dialed.empty()


def test_each_call_reaches_the_right_business():
    switchboard = Switchboard(FakePhone(), DialPolicy(GYM))
    for kind in ("plumber", "restaurant"):
        switchboard.start(CALLER, sample(kind, date.today()))
    assert [switchboard.answering().kind for _ in range(2)] == ["plumber", "restaurant"]
    assert switchboard.answering() is None


def test_first_calls_stop_at_the_daily_cap(world):
    twilio, _, switchboard = world
    switchboard.policy.daily_cap_usd = 0.1
    answer = twilio.post("/voice/incoming", From=CALLER).text
    assert "reached its limit" in answer and "ConversationRelay" not in answer


def test_page_opens_with_a_sample_call(world):
    twilio, _, _ = world
    call = twilio.http.get("/live/sample").json()
    assert call["stage"] == "sample" and "cancelled" in call["callback"]
    assert any(event["allowed"] is False for event in call["events"])


def test_ringing_back_gives_the_result_that_voicemail_did_not(world):
    twilio, phone, _ = world
    ask_for_a_cancellation(twilio)
    twilio.post(phone.dialed.get(timeout=5)[2], CallStatus="no-answer")
    ws, words = take_the_callback(
        twilio, phone.dialed.get(timeout=5)[1], "Please leave a message after the tone."
    )
    assert "Please call me back" in words and "gym" not in words
    ws.close()

    assert "How can I help" in twilio.post("/voice/incoming", From="+13035550123").text
    ws, asked = twilio.connect(twilio.post("/voice/incoming", From=CALLER), CALLER)
    assert "message about your last request" in asked and "gym" not in asked
    ws.send(prompt("Yes."))
    assert "did not pick up" in ws.receive()["token"]
    ws.close()
    assert "How can I help" in twilio.post("/voice/incoming", From=CALLER).text


def test_a_caller_abroad_can_read_the_whole_confirmation_number():
    request = sample("gym", date.today())
    said = "Hi Robin, your confirmation number is PW-58213."
    assert "PW-58213" in view("finished", request, [], said, "PW-58213", True)["callback"]
    assert "PW-58213" not in view("finished", request, [], said, "PW-58213")["callback"]


def test_small_noises_do_not_interrupt(world):
    twilio, _, _ = world
    relay = ET.fromstring(twilio.post("/voice/incoming", From=CALLER).text)[0][0]
    assert relay.get("ignoreBackchannel") == relay.get("echoPromptFiltering") == "true"
    assert "member number" in relay.get("hints")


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
    assert callback == intake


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
    assert "did not pick up" in hear_the_callback(twilio, path)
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
    assert "could not confirm" in hear_the_callback(twilio, path)


def test_dial_failure_is_told_to_the_caller(world):
    twilio, phone, _ = world
    phone.broken = True
    assert "could not get through" in ask_for_a_cancellation(twilio)


def test_unsigned_requests_are_refused(world):
    twilio, phone, _ = world
    assert twilio.http.post("/voice/incoming", data={"From": CALLER}).status_code == 403
    for path in ["/ws/intake", "/ws/gym", "/ws/gym-call", "/ws/callback"]:
        with pytest.raises(InvalidStatus):
            twilio.open(path)


def test_strangers_and_foreign_numbers(world):
    twilio, _, _ = world
    assert "<Reject" in twilio.post("/voice/gym", From=CALLER).text
    assert "<ConversationRelay" in twilio.post("/voice/incoming", From="+442071234567").text
    assert twilio.post("/voice/callback/unknown").status_code == 404
