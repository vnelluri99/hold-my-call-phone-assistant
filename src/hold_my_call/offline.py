"""A keyword stand-in for Claude, so the demo and the tests run with no key.

It knows this mock gym's phrases and nothing else. Passing with it proves the plumbing works. It
says nothing about how well Claude handles the calls.
"""

import re

from .brain import OnText, Reply, ToolCall
from .limits import amounts_in
from .scenarios import MEMBER_NAME, MEMBER_NUMBER

KINDS = [("pause", "pause"), ("upgrade", "upgrade"), ("free", "free_period"), ("rate", "discount")]


class OfflineBrain:
    def __init__(self):
        self._count = 0
        self._silences = 0
        self._staying = False

    def reply(self, system: str, tools: list[dict], messages: list[dict], on_text: OnText) -> Reply:
        latest = messages[-1]["content"]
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
        return Reply(text="No thank you, the member declines. Please cancel the membership.")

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
                text="Hi, I'm an AI assistant calling for a member. "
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

    def _call(self, tool: str, text: str = "", **inputs) -> Reply:
        self._count += 1
        return Reply(
            text=text, tool_calls=[ToolCall(id=f"offline_{self._count}", name=tool, input=inputs)]
        )

    def _finish(self, outcome: str, note: str, text: str) -> Reply:
        return self._call("finish_call", text=text, outcome=outcome, note=note)
