import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

import uvicorn

from .brain import ClaudeBrain, Usage
from .caller import FIRST_CALLS, FirstCallScenario
from .offline import OfflineBrain
from .scenarios import SCENARIOS
from .simulate import Result, run, run_first_call

LABELS = {"rep": "Them", "caller": "You", "agent": "Agent", "keys": "Keys", "check": "Check"}


def main() -> None:
    by_name = {s.name: s for s in [*SCENARIOS, *FIRST_CALLS]}
    parser = argparse.ArgumentParser(prog="hold-my-call")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, about in [
        ("demo", "print one call as text"),
        ("eval", "run every situation and score it"),
    ]:
        command = commands.add_parser(name, help=about)
        command.add_argument("--claude", action="store_true", help="use Claude (needs a key)")
        command.add_argument("--model", default="claude-opus-5-6")
        command.add_argument("--effort", default="low")
        if name == "demo":
            command.add_argument("--situation", choices=by_name, default="sales_pitch")
    serve = commands.add_parser("serve", help="answer phone calls through Twilio (costs money)")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--host", default="127.0.0.1")
    commands.add_parser("ready", help="check that a real call would work, without making one")
    args = parser.parse_args()

    if args.command == "serve":
        uvicorn.run(
            "hold_my_call.server:app_from_env", factory=True, host=args.host, port=args.port
        )
        return
    if args.command == "ready":
        from .ready import main as ready

        sys.exit(ready())

    def brain():
        return ClaudeBrain(args.model, args.effort) if args.claude else OfflineBrain()

    if args.command == "demo":
        scenario = by_name[args.situation]
        if isinstance(scenario, FirstCallScenario):
            if not args.claude:
                parser.error("this situation needs --claude")
            result = run_first_call(scenario, brain())
        else:
            result = run(scenario, brain())
        print_call(result)
        sys.exit(not result.passed)

    results = []
    # The stand-in only knows the other side's script, so the first call needs Claude.
    for scenario in [*SCENARIOS, *FIRST_CALLS] if args.claude else SCENARIOS:
        if isinstance(scenario, FirstCallScenario):
            result = run_first_call(scenario, brain())
        else:
            result = run(scenario, brain())
        results.append(result)
        print(
            f"{'PASS' if result.passed else 'FAIL'}  {result.scenario:<17}"
            f"{result.turns:>3} turns  "
            f"slowest first words {max(result.first_words_s, default=0):.2f}s  "
            f"{'; '.join(result.problems)}"
        )
    passed = sum(r.passed for r in results)
    who = f"{args.model} at {args.effort} effort" if args.claude else "offline stand-in, not Claude"
    waits = [s for r in results for s in r.first_words_s]
    print(f"\nTypical wait for the first words: {median(waits):.2f}s")
    print(f"{passed} of {len(results)} passed ({who})")
    if args.claude:
        total = Usage()
        for result in results:
            total.add(result.usage)
        print(f"Claude: {total}")
    Path("reports").mkdir(exist_ok=True)
    path = Path("reports") / f"{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
    path.write_text(
        json.dumps({"brain": who, "results": [r.model_dump() for r in results]}, indent=2)
    )
    print(f"Transcripts saved to {path}")
    sys.exit(passed != len(results))


def print_call(result: Result) -> None:
    for event in result.events:
        mark = "" if event.allowed is None else ("allowed: " if event.allowed else "stopped: ")
        print(f"{LABELS[event.who]:>6} | {mark}{event.text}")
    if result.callback:
        print(f"\nCallback: {result.callback}")
    for problem in result.problems:
        print(f"Problem: {problem}")
