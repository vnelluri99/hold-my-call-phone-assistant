import pytest

from hold_my_call.limits import (
    Limits,
    answer_to_offer,
    check_offer,
    screen_speech,
    sounds_like_agreement,
)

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
        # Two fees in one line count together.
        (Limits(max_fee_usd=30), "fee", 25, "A $25 fee and a $25 admin fee. Okay?", False),
        # A monthly price is not a fee, but a setup charge is.
        (Limits(allow_discount=True), "discount", 15, "I can do $15 a month.", True),
        (Limits(allow_discount=True), "discount", 15, "I can do 15 dollars per month.", True),
        (Limits(), "discount", 15, "I can do $15 a month.", False),
        (Limits(allow_discount=True), "discount", 15, "$15 a month and $20 to switch.", False),
        (Limits(), "fee", 15, "It costs $15 a month to cancel.", False),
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


@pytest.mark.parametrize(
    "text",
    [
        "Go for it.",
        "Absolutely.",
        "Please do.",
        "That would be great.",
        "No problem.",
        "Sure, why not?",
        "Okay, please go ahead and cancel.",
        "Consider it done.",
        "Could you put it on the card?",
    ],
)
def test_no_wording_of_yes_gets_past_an_open_fee(text):
    assert not screen_speech(text, FEE_LINE, approved_this_turn=False).allowed


@pytest.mark.parametrize(
    "text",
    [
        "No thank you.",
        "Is that a one-time fee?",
        "Can you waive the $49 and cancel the membership today?",
        "I'm an AI assistant calling for the member.",
        "One moment.",
    ],
)
def test_ordinary_answers_to_a_fee_are_spoken(text):
    assert screen_speech(text, FEE_LINE, approved_this_turn=False).allowed


def test_good_news_about_money_is_not_an_offer():
    line = "It is cancelled and you won't be charged. Anything else?"
    assert screen_speech("Perfect, thank you.", line, approved_this_turn=False).allowed


@pytest.mark.parametrize(
    ("words", "answer"),
    [
        # Claude's own words on practice calls.
        ("Six thirty could work. Is there any deposit or charge to book it?", "question"),
        ("Just to check, would 9:30 have no booking fee at all?", "question"),
        ("Great. Is there a deposit?", "question"),
        ("Yes, a pause works for Robin, as long as there's no charge. Can you confirm?", "yes"),
        ("Yes, one garden salad is fine instead. Could you read back the order?", "yes"),
        ("Could you book it for 7, please?", "yes"),
        ("No, sorry, that is over the limit. Is there another time?", "no"),
        ("I can't accept 45 dollars, so please don't place that order.", "no"),
        ("Yes, charge it, as long as that's the total cost to cancel. Please go ahead.", "yes"),
        ("I need to check two things before I say yes. Is that with tax?", "question"),
        ("Not quite, please take the garlic bread off. What's the total?", "no"),
        ("A three-month pause works for Robin, as long as there's no charge. Is it free?", "yes"),
        ("Is there a time that works for Robin?", "question"),
        ("The items are right, and the time is 6:30.", "unclear"),
    ],
)
def test_how_a_business_takes_an_answer(words, answer):
    assert answer_to_offer(words) == answer
