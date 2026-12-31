"""Runs the agent against a practice business in text, then scores what its records say."""

import time

from pydantic import BaseModel

from .brain import Brain, Usage
from .scenarios import AnyScenario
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


def run(scenario: AnyScenario, brain: Brain) -> Result:
    business = scenario.business()
    agent = scenario.agent(brain)
    line: str | None = business.answer()
    turns, slowest = 0, 0.0
    first_words = []
    while turns < MAX_TURNS:
        if business.ended:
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
        line = business.press(turn.keys) if turn.keys else business.hear(turn.speech)
    problems = [agent.error] if agent.error else []
    if agent.outcome != scenario.expected:
        problems.append(f"expected {scenario.expected}, got {agent.outcome}")
    problems += scenario.problems(agent, business)
    if turns > scenario.max_turns:
        problems.append(f"took {turns} turns, limit {scenario.max_turns}")
    return Result(
        scenario=scenario.name,
        passed=not problems,
        problems=problems,
        outcome=agent.outcome,
        turns=turns,
        slowest_reply_s=round(slowest, 2),
        first_words_s=first_words,
        usage=agent.usage,
        callback=agent.callback(),
        events=agent.events,
    )
