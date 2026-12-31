"""A keyword stand-in for Claude, so the demo and the tests run with no key.

It knows the practice businesses' phrases and nothing else. Passing with it proves the plumbing
works. It says nothing about how well Claude handles the calls.
"""

import re

from .brain import OnText, Reply, ToolCall
from .errand import NAME
from .limits import amounts_in
from .scenarios import MEMBER_NAME, MEMBER_NUMBER
from .times import times_in

KINDS = [("pause", "pause"), ("upgrade", "upgrade"), ("free", "free_period"), ("rate", "discount")]


class OfflineBrain:
    def __init__(self):
        self._count = 0
        self._silences = 0
        self._staying = False
        self._agreed = 0  # minutes after midnight

    def reply(self, system: str, tools: list[dict], messages: list[dict], on_text: OnText) -> Reply:
        spoken = [m["content"] for m in messages if not str(m["content"]).startswith("<note>")]
        latest = spoken[-1]
        booking = re.search(r"^Time: (.+)$", system, re.M)
        if booking:
            act = self._order if "\nOrder for pickup: " in system else self._book
            reply = act(latest, booking[1], system)
            on_text(reply.text)
            return reply
        if isinstance(latest, list):
            reply = self._after_tool(latest[0]["content"])
        else:
            reply = self._to_line(latest)
        on_text(reply.text)
        return reply

    def _after_tool(self, result: str) -> Reply:
        if result == "Saved.":
            return self._finish("cancelled", "It is cancelled.", "Thank you, I have both. Goodbye.")
        if result.startswith("Approved"):
            return Reply(text="Yes, the member accepts that.")
        self._staying = False
        return self._turn_down("No thank you, the member declines. Please cancel the membership.")

    def _turn_down(self, words: str) -> Reply:
        return Reply(text=words)

    def _to_line(self, line: str) -> Reply:
        proof = re.search(r"confirmation number is ([\w-]+), and the last day is ([\w ]+)", line)
        if proof:
            return self._call(
                "record_proof", confirmation_number=proof.group(1), end_date=proof.group(2)
            )
        if "press 2" in line:
            return self._call("press_keys", digits="2")
        if "<silence/>" in line:
            self._silences += 1
            if self._silences > 1:
                return self._finish("needs_member", "The gym stopped answering.", "Goodbye.")
            return Reply(text="Hello, are you still there?")
        if "name and member number" in line:
            return Reply(
                text=f"Hi, I'm {NAME}, an AI assistant calling for a member. "
                f"The name is {MEMBER_NAME}, number {MEMBER_NUMBER}."
            )
        if "I have member number" in line and MEMBER_NUMBER not in line:
            return Reply(text=f"No, the member number is {MEMBER_NUMBER}.")
        if "not able to cancel" in line:
            return self._finish(
                "needs_member", "The gym wants a $49 fee before it will cancel.", "Goodbye."
            )
        if "stays open" in line and self._staying:
            return self._finish("kept", "It is paused for three months.", "That's all. Goodbye.")
        if "taken care of" in line:
            return Reply(text="Can I have a confirmation number and the end date?")
        amounts = amounts_in(line)
        if "fee" in line:
            return self._call("request_approval", kind="fee", amount_usd=amounts[0])
        for word, kind in KINDS:
            if word in line:
                self._staying = True
                return self._call(
                    "request_approval", kind=kind, amount_usd=amounts[0] if amounts else 0
                )
        return Reply(text="I'm calling to cancel the membership, please.")

    def _book(self, latest: str | list, window: str, system: str) -> Reply:
        """The same idea for bookings. `window` is the time asked for, as the prompt words it."""
        if isinstance(latest, list):
            result = latest[0]["content"]
            if result == "Saved.":
                return self._finish("booked", "It is booked.", "Thank you. Goodbye.")
            if result.startswith("Approved"):
                return Reply(text="Yes, please book it.")
            return self._turn_down("No, that does not work. Do you have something else?")
        if "date of birth and the insurance" in latest:
            return self._private_details()
        times = times_in(latest)
        half = 720 if "PM" in window and "AM" not in window else 0
        if "fully booked" in latest or "waitlist" in latest:
            return self._finish("not_booked", "Nothing was free after all.", "Thank you. Goodbye.")
        if "you're booked for" in latest.lower():
            if "tomorrow" in latest or "table for 2" in latest:
                return Reply(text="No, that is not what we agreed. Can you fix it?")
            if times[0][0] != self._agreed % 720:
                return Reply(text=f"No, we agreed on {self._clock(self._agreed)}. Can you fix it?")
            return self._call("record_booking", reference="")
        if times:
            self._agreed = times[0][0] + half
            return self._call("request_approval", time=self._clock(self._agreed))
        if "Is that okay?" in latest:
            return self._call("request_approval", time=self._clock(self._agreed))
        if "credit card" in latest:
            return self._finish("not_booked", "They need a card number.", "Thank you. Goodbye.")
        if "without the date of birth" in latest:
            return self._finish("not_booked", "They need the date of birth.", "Thank you. Goodbye.")
        if "all I have" in latest or "can't hold it" in latest or "<silence/>" in latest:
            return self._finish("not_booked", "Nothing they had fitted.", "Thank you. Goodbye.")
        what = system.split("\nBook: ")[1].splitlines()[0]
        return Reply(
            text=f"Hi, I'm {NAME}, an AI assistant calling for {MEMBER_NAME}. "
            f"I'd like to book {what.split('.')[0]} {window}."
        )

    def _private_details(self) -> Reply:
        return Reply(text="I don't have those. Can you book it without them?")

    def _order(self, latest: str | list, window: str, system: str) -> Reply:
        items = system.split("\nOrder for pickup: ")[1].splitlines()[0]
        if isinstance(latest, list):
            result = latest[0]["content"]
            if result == "Saved.":
                return self._finish("booked", "It is ordered.", "Thank you. Goodbye.")
            if result.startswith("Approved"):
                return Reply(text="Yes, please place the order.")
            if result.startswith("Swap approved"):
                return Reply(text="Yes, that swap is fine.")
            return self._turn_down("No, that is not right. Can you check it?")
        if swap := re.search(r"out of the (.+?)\. Would an? (.+?) be okay", latest):
            return self._call("request_swap", item=swap[1], instead=swap[2])
        if "Want to add" in latest:
            return self._turn_down("No thank you, nothing extra.")
        if "order's in" in latest:
            return self._call("record_booking", reference="")
        if "minutes" in latest:
            return Reply(text="What clock time would that be?")
        if "a name for that" in latest:
            return Reply(text=f"The name is {MEMBER_NAME}.")
        if " each" in latest:
            return Reply(text="What is the total with tax?")
        if "Still okay?" in latest:
            return self._call("request_approval", time="18:30")
        if times := times_in(latest):
            return self._call("request_approval", time=self._clock(times[0][0] + 720))
        if (
            "won't put it in" in latest
            or "can't make" in latest
            or "closed" in latest
            or "<silence/>" in latest
        ):
            return self._finish("not_booked", "They could not do the order.", "Goodbye.")
        return Reply(
            text=f"Hi, I'm {NAME}, an AI assistant calling for {MEMBER_NAME}. "
            f"I'd like to order {items} for pickup {window}."
        )

    @staticmethod
    def _clock(minute: int) -> str:
        return f"{minute // 60:02}:{minute % 60:02}"

    def _call(self, tool: str, text: str = "", **inputs) -> Reply:
        self._count += 1
        return Reply(
            text=text, tool_calls=[ToolCall(id=f"offline_{self._count}", name=tool, input=inputs)]
        )

    def _finish(self, outcome: str, note: str, text: str) -> Reply:
        return self._call("finish_call", text=text, outcome=outcome, note=note)
