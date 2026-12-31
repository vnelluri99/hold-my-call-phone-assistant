import pytest

from hold_my_call.times import said, spoken, times_in


@pytest.mark.parametrize(
    ("text", "times"),
    [
        ("I could do 8:30.", ["8:30"]),
        ("Between 6 and 8 PM on January 8 for 4 people", ["6", "8"]),
        ("How about seven thirty?", ["7:30"]),
        ("half past seven, or quarter to nine", ["7:30", "8:45"]),
        ("six o\u2019clock", ["6"]),
        ("We have 7 or 9:15.", ["7", "9:15"]),
        ("19:30", ["7:30"]),
        ("7 30 p.m.", ["7:30"]),
        ("noon", ["12"]),
        ("2 pizzas and 1 caesar salad, or 3 rolls", []),
        ("We have 6 and 7 on Friday, or 8 tomorrow.", ["6", "7", "8"]),
        ("Sorry, I meant 8. Or make it 9.", ["8", "9"]),
        ("You're booked for 8.", ["8"]),
        ("You're booked for 4 people.", []),
        ("a $20 deposit for a party of 4", []),
        ("at fifty dollars, in about 30 minutes", []),
        ("It's $8.30 for the 3rd time", []),
    ],
)
def test_times_in(text, times):
    assert [spoken(minute).split()[0] for minute, _ in times_in(text)] == times


def test_half_of_the_day_counts_only_when_said():
    assert said(19 * 60, "at 7") and said(19 * 60, "7 PM") and not said(19 * 60, "7 AM")
    assert not said(19 * 60, "7 in the morning")
    assert said(720, "noon") and not said(0, "noon")
