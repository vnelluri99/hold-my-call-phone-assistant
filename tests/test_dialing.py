from datetime import date

import pytest

from hold_my_call.dialing import DialPolicy, DialRefused, is_us_number
from hold_my_call.store import Store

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


def test_first_calls_are_limited_too():
    policy = DialPolicy(GYM, max_calls_per_person=1, daily_cap_usd=1)
    for _ in range(3):
        policy.take_call(CALLER, 0.25)
    with pytest.raises(DialRefused, match="caller"):
        policy.take_call(CALLER, 0.25)
    policy.take_call("anonymous", 0.25)
    with pytest.raises(DialRefused, match="spending"):
        policy.take_call("+13035550123", 0.25)


def test_callers_abroad_can_call_but_are_never_rung():
    policy = DialPolicy(GYM)
    policy.authorize(GYM, "+442071234567", True, 0.1)
    with pytest.raises(DialRefused, match="US"):
        policy.authorize("+442071234567", "+442071234567", True, 0)


def test_a_restart_remembers_what_today_cost(tmp_path):
    path = str(tmp_path / "calls.db")
    DialPolicy(GYM, daily_cap_usd=1, ledger=Store(path)).authorize(GYM, CALLER, True, 0.9)
    with pytest.raises(DialRefused, match="spending"):
        DialPolicy(GYM, daily_cap_usd=1, ledger=Store(path)).authorize(GYM, CALLER, True, 0.9)


def test_a_promised_callback_goes_out_even_over_the_cap(tmp_path):
    store = Store(str(tmp_path / "calls.db"))
    DialPolicy(GYM, ledger=store).authorize(GYM, CALLER, True, 4)
    policy = DialPolicy(GYM, daily_cap_usd=3, ledger=store)
    policy.authorize(CALLER, CALLER, True, 0)
    with pytest.raises(DialRefused):
        policy.authorize(GYM, CALLER, True, 0.5)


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
