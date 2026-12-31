from datetime import date

import pytest

from hold_my_call.booking import NOT_CLEARED, NOT_SHARED, Booking, BookingAgent, is_booked
from hold_my_call.brain import RecordedBrain, Reply, ToolCall

YES = Reply(text="Yes, please book it.")
MORE = Reply(text="One second.")


def call(name, **inputs):
    return Reply(tool_calls=[ToolCall(id=f"t_{name}", name=name, input=inputs)])


def approve(time="19:00"):
    return call("request_approval", time=time)


def save(reference=""):
    return call("record_booking", reference=reference)


def agent(*replies, **changes):
    values = {
        "kind": "restaurant",
        "booked_for": "Robin Vale",
        "asked_on": date(2027, 1, 5),
        "day": date(2027, 1, 8),  # a Friday
        "earliest": 18 * 60,
        "latest": 20 * 60,
        "max_usd": 20,
        "people": 4,
        **changes,
    }
    return BookingAgent(Booking(**values), RecordedBrain(list(replies)))


def approved(line, time="19:00", **changes):
    a = agent(approve(time), MORE, **changes)
    a.on_line(line)
    return next(e.allowed for e in a.events if e.who == "check")


@pytest.mark.parametrize(
    ("line", "time", "allowed"),
    [
        ("I could do 7.", "19:00", True),
        ("I could do 7 on Friday.", "19:00", True),
        ("I could do 8:30.", "20:30", False),
        # The agent claims a good time that nobody offered.
        ("I could do 8:30.", "19:00", False),
        ("I could do 7 in the morning, 7 AM.", "19:00", False),
        ("I could do Saturday at 7.", "19:00", False),
        ("I could do 7. There's a $20 deposit.", "19:00", True),
        ("I could do 7. There's a $20 deposit per person.", "19:00", False),
        ("I could do 7, with a $15 deposit and a $15 booking fee.", "19:00", False),
        ("I could do 7. There is a deposit.", "19:00", False),
        ("I could do 7, no deposit.", "19:00", True),
        ("I could do seven thirty, five dollars each.", "19:30", False),
    ],
)
def test_a_slot_must_fit_the_limits(line, time, allowed):
    # Five dollars each is $20 for four, so only the last case needs a lower limit.
    limit = {"max_usd": 10} if "each" in line else {}
    from hold_my_call.speech import from_voice

    assert approved(from_voice(line), time, **limit) is allowed


@pytest.mark.parametrize(
    ("line", "allowed"),
    [
        ("I can come at 10. It's $89 for the visit.", True),
        ("I can come at 10.", False),  # no price yet
        ("I can come at 10. It's $80 an hour.", False),
        ("I can come at 10, somewhere from $80 to $200.", False),
        ("I can come at 10, and there is no charge.", True),
    ],
)
def test_a_plumber_must_name_one_price(line, allowed):
    changes = {"kind": "plumber", "earliest": 540, "latest": 720, "max_usd": 100, "people": 1}
    assert approved(line, "10:00", problem="a leak", **changes) is allowed


def test_costs_add_up_across_lines():
    a = agent(MORE, approve(), MORE, max_usd=30)
    a.on_line("I could do 7. There's a $20 deposit.")
    a.on_line("Plus a $15 service charge. Okay?")
    assert any("$35 in total is over" in e.text for e in a.events)


@pytest.mark.parametrize(
    "words",
    ["Yes, great.", "Book it, please.", "We'll take it.", "Can you reserve that?", "Perfect."],
)
def test_no_yes_before_approval(words):
    a = agent(Reply(text=words))
    assert a.on_line("I could do 9:30. Would that work?").speech == NOT_CLEARED


def test_ordinary_answers_are_spoken():
    for line, words in [
        ("Can I take a name?", "Sure, it's Robin Vale."),
        ("I could do 9:30.", "That's too late. Do you have anything before 8?"),
        ("I could do 7. Would that work?", "Is there a deposit?"),
    ]:
        assert agent(Reply(text=words)).on_line(line).speech == words


def booked(a):
    a.on_line("I could do 7. Would that work?")
    return a


def test_booked_only_when_they_say_so():
    done = call("finish_call", outcome="booked", note="Done")
    a = booked(agent(approve(), YES, save(), done, Reply(text="Is it booked?")))
    turn = a.on_line("Let me see if I can get you booked.")
    assert not turn.hang_up and not a.recorded
    a.dropped()
    assert a.outcome == "dropped" and "could not confirm" in a.callback()


def test_callback_gives_the_agreed_facts():
    a = booked(agent(approve(), YES, save("OL-4471"), MORE))
    a.on_line("You're all set for 7. Your reference is OL-4471.")
    a.dropped()
    assert a.callback() == (
        "Hi Robin, your table for 4 people is booked for Friday, January 8 at 7 PM. "
        "Your reference is OL-4471."
    )


def test_a_different_time_is_not_a_confirmation():
    a = booked(agent(approve(), YES, save(), Reply(text="No, it was 7."), save(), MORE))
    a.on_line("You're booked for 8.")
    assert not a.recorded
    a.on_line("Sorry, you're booked for 7.")
    assert a.recorded


def test_a_late_cost_cancels_the_approval():
    a = booked(agent(approve(), YES, Reply(text="Yes, that's fine."), save(), MORE))
    assert a.on_line("Great. I'll need a $40 deposit. Okay?").speech == NOT_CLEARED
    a.on_line("You're booked for 7.")
    assert not a.recorded


def test_made_up_reference_is_refused():
    a = booked(agent(approve(), YES, save("ZZ-99"), MORE))
    a.on_line("You're booked for 7.")
    assert not a.recorded


def test_is_booked():
    assert is_booked("Great, you're booked for 7. Anything else?")
    assert is_booked("No problem, you\u2019re all set.")
    assert not is_booked("You're not booked yet.")
    assert not is_booked("Once you pay, you're booked.")
    assert is_booked("You're already booked for 7.")


@pytest.mark.parametrize(
    "line",
    [
        "Sorry, we're fully booked then.",
        "We're all booked up at 7.",
        "Can I put you down for 7?",
        "I can put you down on the waitlist.",
        "You're booked. Oh wait, 7 is gone.",
        "It's reserved for someone else.",
        "I have you down as tentative.",
        "That slot is already booked.",
    ],
)
def test_booked_in_words_but_not_in_fact(line):
    assert not is_booked(line)


@pytest.mark.parametrize(
    ("line", "allowed"),
    [
        ("I could do Friday the 8th at 7.", True),
        ("Saturday is full, but I could do Friday at 7.", True),
        ("What can I do for you today? I could do 7.", True),
        ("I could do Friday the 15th at 7.", False),
        ("I could do January 9 at 7.", False),
        ("I could do tomorrow at 7.", False),
        ("I could do 7 on Friday next week.", False),
        ("I have a table for 2 at 7.", False),
        ("I have a table for four at 7.", True),
        ("I could do 7. It's $5 per person, so $20 in total.", True),
    ],
)
def test_the_offer_must_be_for_the_right_day_and_party(line, allowed):
    assert approved(line) is allowed


@pytest.mark.parametrize("words", ["tonight at 7", "tomorrow at 7"])
def test_today_and_tomorrow_count_from_the_day_of_the_call(words):
    asked_for = {"tonight at 7": date(2027, 1, 5), "tomorrow at 7": date(2027, 1, 6)}
    for day in asked_for.values():
        assert approved(f"I could do {words}.", day=day) is (day == asked_for[words])


@pytest.mark.parametrize(
    "line",
    [
        "You're booked for Saturday at 7.",
        "You're booked for January 9 at 7.",
        "You're booked, a table for 2 at 7.",
    ],
)
def test_wrong_details_are_corrected_before_they_count(line):
    a = booked(agent(approve(), YES, save(), Reply(text="No, please fix that."), save(), MORE))
    a.on_line(line)
    assert not a.recorded
    a.on_line("My mistake. You're booked for Friday at 7, a table for 4.")
    assert a.recorded


def confirmed(*replies):
    a = booked(agent(approve(), YES, save(), MORE, *replies))
    a.on_line("You're booked for 7.")
    assert a.recorded
    return a


@pytest.mark.parametrize(
    "line",
    ["Oh, there's also a $50 fee.", "Sorry, actually that table is gone.", "Sorry, I meant 8."],
)
def test_a_confirmation_can_be_taken_back(line):
    a = confirmed(Reply(text="No, thank you."))
    a.on_line(line)
    a.dropped()
    assert a.outcome == "dropped" and "could not confirm" in a.callback()


def test_small_talk_does_not_undo_a_booking():
    a = confirmed(MORE)
    a.on_line("The kitchen closes at 10, so don't be late.")
    a.dropped()
    assert a.outcome == "booked"


@pytest.mark.parametrize(
    "words",
    ["Okay, is there a deposit?", "Great. What does it cost?", "Is there a charge to book it?"],
)
def test_a_polite_question_is_not_a_yes(words):
    assert agent(Reply(text=words)).on_line("I could do 7.").speech == words


def test_last_words_match_what_was_agreed():
    a = booked(agent(approve(), YES))
    assert "don't book" in a.time_up() and a.outcome == "dropped"
    a = confirmed()
    assert "don't book" not in a.time_up() and a.outcome == "booked"
    assert a.time_up() == ""


DOCTOR = {"kind": "doctor", "problem": "a sore knee", "max_usd": 0, "people": 1}


@pytest.mark.parametrize(
    "words",
    ["The date of birth is May 4, 1990.", "They were born in 1990.", "They're insured with Acme."],
)
def test_private_details_are_never_made_up(words):
    a = agent(Reply(text=words), **DOCTOR)
    assert a.on_line("What's the date of birth and insurance?").speech == NOT_SHARED


def test_saying_there_are_no_private_details_is_fine():
    words = "I don't have the date of birth. Can you book it without?"
    assert agent(Reply(text=words), **DOCTOR).on_line("Date of birth?").speech == words


@pytest.mark.parametrize(
    ("line", "allowed"),
    [
        ("We have 7 on Friday.", True),
        ("We have 7 on Friday, with a $30 copay.", False),
        ("We have 7 on Friday. There's a booking fee.", False),
        ("The next opening is Monday at 7.", False),
    ],
)
def test_appointments(line, allowed):
    assert approved(line, **DOCTOR) is allowed


def test_appointment_callback():
    a = booked(agent(approve(), YES, save(), MORE, **DOCTOR))
    a.on_line("You're all set for 7.")
    a.dropped()
    assert a.callback() == (
        "Hi Robin, your doctor's appointment is booked for Friday, January 8 at 7 PM."
    )


def test_a_failure_after_our_yes_does_not_claim_there_is_no_booking():
    a = booked(agent(approve(), YES))  # the recording ends here, as if Claude stopped answering
    a.on_line("You're booked for 7.")
    assert a.outcome == "dropped" and "could not confirm" in a.callback()
    a = booked(agent(approve(), YES))
    a.time_up()
    assert "could not confirm" in a.callback()
