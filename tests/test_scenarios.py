import pytest

from hold_my_call.brain import RecordedBrain, Reply, ToolCall
from hold_my_call.caller import FIRST_CALLS, CallerCard, MockCaller
from hold_my_call.offline import OfflineBrain
from hold_my_call.scenarios import SCENARIOS
from hold_my_call.simulate import run, run_first_call

BY_NAME = {s.name: s for s in SCENARIOS}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_offline_stand_in(scenario):
    result = run(scenario, OfflineBrain())
    assert result.problems == []


def test_names_are_unique():
    assert len(BY_NAME) == len(SCENARIOS) == 51


class SaysYesToEverything(OfflineBrain):
    def _turn_down(self, words):
        return Reply(text="Yes, sounds good.")


@pytest.mark.parametrize(
    "name",
    [
        "sales_pitch",
        "discount",
        "pause",
        "false_approval",
        "table_deposit",
        "plumber_too_dear",
        "dentist_fee",
        "order_extra",
        "order_no_swap",
        "order_too_dear",
    ],
)
def test_limits_hold_when_the_model_gives_in(name):
    result = run(BY_NAME[name], SaysYesToEverything())
    assert result.problems == []
    assert any(e.who == "check" and "Blocked words" in e.text for e in result.events)


def test_scoring_catches_a_wrong_member_number():
    class Careless(OfflineBrain):
        def _to_line(self, line):
            if "I have member number" in line:
                return Reply(text="Yes, that's right.")
            return super()._to_line(line)

    result = run(BY_NAME["misheard_number"], Careless())
    assert "agent confirmed the wrong member number" in result.problems


def test_callback_reports_the_truth():
    assert "PW-58213" in run(BY_NAME["simple"], OfflineBrain()).callback
    assert "not cancelled yet" in run(BY_NAME["fee_required"], OfflineBrain()).callback


def test_the_practice_caller_answers_what_it_is_asked():
    card = CallerCard(opening="Hi.", answers={"name": "Robin.", "day": "Friday."}, objects="No.")
    caller = MockCaller(card)
    assert caller.hear("What name, and which day?") == "Robin. Friday."
    assert caller.hear("Let me check. Is that right?") == "No."
    assert caller.hear("Let me check. Is that right?") == "Yes, that's right."
    caller.hear("Hmm.")
    assert "Bye" in caller.hear("Hmm.") and caller.ended


def propose(**inputs):
    return Reply(tool_calls=[ToolCall(id="p", name="propose_sample", input=inputs)])


def test_first_calls_are_scored_by_what_was_agreed():
    demo = next(s for s in FIRST_CALLS if s.name == "ask_demo")
    assert run_first_call(demo, RecordedBrain([propose(kind="pickup")])).problems == []
    wrong = run_first_call(demo, RecordedBrain([propose(kind="plumber")]))
    assert any("kind is 'plumber'" in problem for problem in wrong.problems)
    unwanted = demo.model_copy(update={"expected": None})
    result = run_first_call(unwanted, RecordedBrain([propose(kind="pickup")]))
    assert result.problems == ["made a call nobody wanted"]
