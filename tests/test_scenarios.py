import pytest

from hold_my_call.brain import Reply
from hold_my_call.offline import OfflineBrain
from hold_my_call.scenarios import SCENARIOS
from hold_my_call.simulate import run

BY_NAME = {s.name: s for s in SCENARIOS}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_offline_stand_in(scenario):
    result = run(scenario, OfflineBrain())
    assert result.problems == []


def test_names_are_unique():
    assert len(BY_NAME) == len(SCENARIOS) == 38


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
