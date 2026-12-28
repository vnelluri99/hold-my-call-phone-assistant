from datetime import date

import pytest

from hold_my_call.dialing import DialPolicy, DialRefused, is_us_number

GYM, CALLER = "+15125550100", "+12145550123"


def test_us_numbers_only():
    assert is_us_number(CALLER)
    for number in ["+14165550123", "+18765550123", "+442071234567", "2145550123", "+1911"]:
        assert not is_us_number(number)


def test_only_the_gym_and_the_caller():
    policy = DialPolicy(GYM)
    policy.authorize(GYM, CALLER, False, 0.5)
    policy.authorize(CALLER, CALLER, True, 0.1)
    with pytest.raises(DialRefused, match="allowed list"):
        policy.authorize("+13035550123", CALLER, True, 0.1)


def test_callback_needs_consent():
    with pytest.raises(DialRefused, match="callback"):
        DialPolicy(GYM).authorize(CALLER, CALLER, False, 0.1)


def test_calls_per_person():
    policy = DialPolicy(GYM, max_calls_per_person=1)
    policy.authorize(GYM, CALLER, True, 0.1)
    policy.authorize(CALLER, CALLER, True, 0.1)  # the callback still goes through
    with pytest.raises(DialRefused, match="limit"):
        policy.authorize(GYM, CALLER, True, 0.1)


def test_daily_cap_resets_the_next_day():
    day = [date(2027, 1, 4)]
    policy = DialPolicy(GYM, daily_cap_usd=1, today=lambda: day[0])
    policy.authorize(GYM, CALLER, True, 0.9)
    with pytest.raises(DialRefused, match="spending"):
        policy.authorize(GYM, CALLER, True, 0.2)
    day[0] = date(2027, 1, 5)
    policy.authorize(GYM, CALLER, True, 0.9)
