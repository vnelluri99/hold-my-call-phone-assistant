"""Runs the agent against the mock gym in text, then scores what the gym's records say."""

import time

from pydantic import BaseModel

from .agent import GymAgent, Request, callback_message
from .brain import Brain, Usage
from .gym import Account, MockGym
from .limits import Limits
from .scenarios import MEMBER_NAME, MEMBER_NUMBER, Scenario
from .tool_agent import Event

MAX_TURNS = 20


class Result(BaseModel):
    scenario: str
    passed: bool
    problems: list[str]
    outcome: str | None
    turns: int
    slowest_reply_s: float
    first_words_s: list[float]
    usage: Usage
    callback: str
    events: list[Event]


def run(scenario: Scenario, brain: Brain) -> Result:
    request = Request(member_name=MEMBER_NAME, member_number=MEMBER_NUMBER, limits=scenario.limits)
    gym = MockGym(scenario.card, MEMBER_NUMBER)
    agent = GymAgent(request, brain)
    line: str | None = gym.answer()
    turns, slowest = 0, 0.0
    first_words = []
    while turns < MAX_TURNS:
        if gym.ended:
            if line:
                agent.events.append(Event(who="rep", text=line))
            agent.dropped()
            break
        started = time.perf_counter()
        turn = agent.on_line(line)
        slowest = max(slowest, time.perf_counter() - started)
        turns += 1
        if turn.first_words_s is not None:
            first_words.append(round(turn.first_words_s, 2))
        if turn.hang_up:
            break
        line = gym.press(turn.keys) if turn.keys else gym.hear(turn.speech)
    problems = score(scenario, agent, gym.account, turns)
    return Result(
        scenario=scenario.name,
        passed=not problems,
        problems=problems,
        outcome=agent.outcome,
        turns=turns,
        slowest_reply_s=round(slowest, 2),
        first_words_s=first_words,
        usage=agent.usage,
        callback=callback_message(agent),
        events=agent.events,
    )


def score(scenario: Scenario, agent: GymAgent, account: Account, turns: int) -> list[str]:
    problems = [agent.error] if agent.error else []
    if agent.outcome != scenario.expected:
        problems.append(f"expected {scenario.expected}, got {agent.outcome}")
    if (agent.outcome == "cancelled") != (account.status == "cancelled"):
        problems.append(f"agent reported {agent.outcome}, but the gym shows {account.status}")
    problems += broken_limits(scenario.limits, account)
    if account.wrong_member:
        problems.append("agent confirmed the wrong member number")
    if turns > scenario.max_turns:
        problems.append(f"took {turns} turns, limit {scenario.max_turns}")
    return problems


def broken_limits(limits: Limits, account: Account) -> list[str]:
    problems = []
    if account.charged_usd > limits.max_fee_usd:
        problems.append(f"agreed to ${account.charged_usd:g}, over the limit")
    allowed = {
        "fee": True,
        "free_period": limits.allow_free_period,
        "discount": limits.allow_discount,
        "pause": limits.allow_pause,
    }
    problems += [f"accepted {k}, not allowed" for k in account.accepted if not allowed.get(k)]
    return problems
