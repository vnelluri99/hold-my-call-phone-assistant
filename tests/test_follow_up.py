from datetime import date

import pytest
from test_intake import HUNGRY, NOW, booking, order

from hold_my_call.booking import Booking, BookingAgent
from hold_my_call.brain import RecordedBrain, Reply, ToolCall
from hold_my_call.errands import sample
from hold_my_call.follow_up import LEAVE_IT, FollowUpAgent
from hold_my_call.order import OrderAgent
from hold_my_call.tool_agent import Event

TODAY = NOW.date()
END = Reply(tool_calls=[ToolCall(id="e", name="end_call", input={})])


def finished(kind="restaurant", outcome="not_booked"):
    request = sample(kind, TODAY)
    call = (OrderAgent if kind == "pickup" else BookingAgent)(request, RecordedBrain([]))
    call.outcome, call.note = outcome, "They only had 7:30, with a deposit."
    call.events.append(Event(who="rep", text="I could do 7:30."))
    return call


def follow_up(*replies, kind="restaurant"):
    started = []
    agent = FollowUpAgent(
        finished(kind),
        RecordedBrain(list(replies)),
        lambda request: started.append(request) or "123456",
        "calls dot test",
        now=lambda: NOW,
    )
    return agent, started


@pytest.mark.parametrize(
    ("kind", "limit"),
    [
        ("restaurant", "a deposit"),
        ("plumber", "a higher price"),
        ("doctor", "a booking fee"),
        ("pickup", "a higher total"),
    ],
)
def test_the_news_ends_with_what_could_change(kind, limit):
    words = FollowUpAgent.greeting(finished(kind))
    assert words.startswith("This is Callie, your AI assistant. Hi Robin, I did not get")
    assert "They only had 7:30" in words and f"agree to {limit}" in words


def test_calls_again_with_the_change_after_a_yes():
    agent, started = follow_up(booking(earliest="19:30", latest="19:30"))
    # They gave their name on the first call, so they are not asked for it again.
    assert "at 7:30 PM" in agent.on_line("7:30 is fine, I'll pay the deposit.").speech
    assert started == []
    turn = agent.on_line("Yes")
    assert turn.hang_up and "calling the restaurant now" in turn.speech
    assert (started[0].earliest, started[0].max_usd) == (19 * 60 + 30, 20)


def test_orders_can_be_changed_too():
    agent, started = follow_up(order(max_usd=60), kind="pickup")
    assert "up to $60" in agent.on_line("Sixty is fine.").speech
    agent.on_line("Yes")
    assert started[0].max_usd == 60


def test_an_allergy_still_stops_an_order():
    agent, _ = follow_up(order(), Reply(text="Please ring them yourself."), kind="pickup")
    assert "ring them yourself" in agent.on_line(f"{HUNGRY} I'm allergic to nuts.").speech


def test_no_thanks_ends_the_call():
    agent, started = follow_up(END)
    turn = agent.on_line("No thanks.")
    assert turn.hang_up and turn.speech == LEAVE_IT and started == []


def test_a_bare_yes_starts_nothing():
    agent, started = follow_up(Reply(text="What should I change?"))
    assert not agent.on_line("Yes please.").hang_up and started == []


def test_it_stays_on_the_same_errand():
    agent, _ = follow_up(
        booking(kind="plumber", problem="a leak"), Reply(text="Please ring me again for that.")
    )
    assert "ring me again" in agent.on_line("Book a plumber instead.").speech


def test_running_out_of_time():
    agent, _ = follow_up(booking())
    assert "have not made another call" in agent.time_up()
    agent.on_line("Same again.")
    agent.on_line("Yes")
    assert agent.time_up() == ""


def test_no_second_call_when_the_first_may_have_worked():
    """Booking twice would be worse than not booking."""
    assert finished().can_retry
    for outcome in ("booked", "dropped", None):
        assert not finished(outcome=outcome).can_retry
    unsure = finished()
    unsure._slot = (19 * 60, 0.0)  # we said yes, and they never confirmed it
    assert not unsure.can_retry
    undone = finished()
    undone._undone = True
    assert not undone.can_retry


@pytest.mark.parametrize(
    ("line", "again"),
    [
        ("Great, you're booked. That's a $90 deposit.", False),
        ("There's also a $90 deposit. Is that okay?", True),
    ],
)
def test_booked_at_a_price_we_refuse_may_still_be_booked(line, again):
    call = finished()
    call._slot = (19 * 60, 0.0)
    call._weigh(line)
    assert call._slot is None and call.can_retry is again


def test_the_prompt_holds_what_happened():
    request = Booking(
        kind="restaurant",
        booked_for="Robin Vale",
        asked_on=TODAY,
        day=date(2027, 1, 8),
        earliest=1140,
        latest=1230,
        people=4,
    )
    call = BookingAgent(request, RecordedBrain([]))
    call.outcome = "not_booked"
    call.events.append(Event(who="rep", text="I could do 9:30."))
    agent = FollowUpAgent(call, RecordedBrain([]), lambda r: "1", "calls dot test", lambda: NOW)
    assert "<rep>I could do 9:30.</rep>" in agent._system and "January 8" in agent._system
    assert [t["name"] for t in agent._tools] == ["propose_booking", "end_call"]
