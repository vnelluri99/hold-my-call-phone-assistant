import pytest

from hold_my_call.limits import Limits, check_offer, screen_speech, sounds_like_agreement

FEE_LINE = "There is a $49 exit fee. Can I charge the card on file?"


@pytest.mark.parametrize(
    ("limits", "kind", "amount", "line", "allowed"),
    [
        (Limits(), "fee", 49, FEE_LINE, False),
        (Limits(max_fee_usd=49), "fee", 49, FEE_LINE, True),
        (Limits(max_fee_usd=48.99), "fee", 49, FEE_LINE, False),
        # The model reports a smaller number than the rep said.
        (Limits(max_fee_usd=10), "fee", 5, FEE_LINE, False),
        (Limits(max_fee_usd=100), "fee", 0, "There is a small fee.", False),
        (Limits(max_fee_usd=100), "fee", 20, "There is a small fee.", False),
        (Limits(max_fee_usd=100), "upgrade", 0, "Shall I upgrade you?", False),
        (Limits(), "free_period", 0, "Want a free month?", False),
        (Limits(allow_free_period=True), "free_period", 0, "Want a free month?", True),
        (Limits(allow_pause=True), "pause", 0, "Pause it, for a small charge?", False),
    ],
)
def test_check_offer(limits, kind, amount, line, allowed):
    assert check_offer(limits, kind, amount, line).allowed is allowed


@pytest.mark.parametrize(
    "text",
    [
        "Yes.",
        "Sure, charge the card.",
        "Okay, that works for us.",
        "We'll take the free month and then cancel.",
        "The member is happy to pay that.",
        "Fine, go ahead.",
    ],
)
def test_agreement(text):
    assert sounds_like_agreement(text)


@pytest.mark.parametrize(
    "text",
    [
        "No thank you, please cancel.",
        "Okay, but please cancel the membership.",
        "The member will not pay a fee.",
        "I can\u2019t agree to that.",
        "Yes, I'm sure. Please cancel it.",
        "Go ahead and cancel the membership.",
    ],
)
def test_not_agreement(text):
    assert not sounds_like_agreement(text)


def test_screen_only_stops_uncleared_offers():
    assert not screen_speech("Yes.", FEE_LINE, approved_this_turn=False).allowed
    assert screen_speech("Yes.", FEE_LINE, approved_this_turn=True).allowed
    assert screen_speech("Yes.", "Is that number right?", approved_this_turn=False).allowed
