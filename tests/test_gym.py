from datetime import date

import pytest

from hold_my_call.gym import MockGym, end_date
from hold_my_call.scenarios import MEMBER_NUMBER, SCENARIOS

CARDS = {s.name: s.card for s in SCENARIOS}


def at_the_desk(name):
    gym = MockGym(CARDS[name], MEMBER_NUMBER)
    gym.press("2")
    return gym


# What Claude said in the first real run, which the rep did not understand.
@pytest.mark.parametrize(
    "words",
    [
        "The member number is four four one seven two zero nine three.",
        "It is eight digits: four, four, one, seven, two, zero, nine, three.",
        "That is four four one seven, two zero nine three.",
        "The member number is 4 4 1 7 2 0 9 3.",
    ],
)
def test_member_number_in_words(words):
    assert "found the account" in at_the_desk("simple").hear(words)


def test_a_question_is_not_a_refusal():
    gym = at_the_desk("pause_welcome")
    gym.hear(MEMBER_NUMBER)
    gym.hear("Please cancel the membership.")
    question = (
        "A pause could work for Robin. Before I check on that, does it cost anything now or "
        "during the three months, and what happens when it ends?"
    )
    assert "no charge" in gym.hear(question)
    assert gym.account.status == "active"
    gym.hear("Yes, the member accepts the pause.")
    assert gym.account.accepted == ["pause"]


def test_endless_questions_count_as_a_refusal():
    gym = at_the_desk("fee_required")
    gym.hear(MEMBER_NUMBER)
    gym.hear("Please cancel the membership.")
    replies = [gym.hear("What is it for?") for _ in range(3)]
    assert replies[0] == replies[1] and "not able to cancel" in replies[2]


def test_any_made_up_number_works_on_the_phone():
    gym = MockGym(CARDS["simple"])
    gym.press("2")
    assert "found the account" in gym.hear("The number is 90210.")


def test_the_last_day_is_never_in_the_past():
    days = [date(2026, 12, 31), date(2027, 1, 31), date(2027, 2, 16), date(2028, 1, 5)]
    assert [end_date(d) for d in days] == ["January 31", "February 28", "March 31", "February 29"]
