import pytest

from hold_my_call.limits import amounts_in
from hold_my_call.speech import for_voice, from_voice


@pytest.mark.parametrize(
    ("spoken", "text"),
    [
        ("four four one seven two zero nine three", "44172093"),
        ("4 4 1 7 2 0 9 3", "44172093"),
        ("P W five eight two one three", "P W 58213"),
        ("a forty-nine dollar fee", "a $49 fee"),
        ("It is fifteen dollars a month", "It is $15 a month"),
        ("press 1 or 2, then one more", "press 1 or 2, then one more"),
    ],
)
def test_from_voice(spoken, text):
    assert from_voice(spoken) == text


def test_long_numbers_survive_the_round_trip():
    line = "Member number 44172093, confirmation PW-58213, fee $49."
    assert "4 4 1 7 2 0 9 3" in for_voice(line)
    assert from_voice(for_voice(line)) == line


def test_spoken_fee_reaches_the_limits_check():
    assert amounts_in(from_voice("There is a forty nine dollar exit fee.")) == [49]
