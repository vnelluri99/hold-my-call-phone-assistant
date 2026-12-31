# Hold My Call

A phone assistant for people who find phone calls hard, for example because of phone anxiety or a
speech difficulty. Call it, say what you need, and it makes the call for you, then rings you back with
the result. If a booking falls through, it asks what you'd like to change and tries again. You set the
limits, and code holds it to them.

| It can | You decide |
| --- | --- |
| Cancel a gym membership, through the menu and the sales pitch | The most you will pay, and which offers to refuse |
| Book a restaurant table | The day, the times that suit you, how many people, the highest deposit |
| Book a plumber | The problem, the day and times, the most a visit may cost |
| Book a doctor or dentist | The day and times, the highest booking fee. It gives out no health or insurance details |
| Order food for pickup | Up to three items, the pickup time, the highest total, and whether swaps are fine |

The assistant is called Vaani, which means "voice" in Sanskrit and Hindi, and always says it is an AI.

**Status:** the gym and restaurant errands have each had a real run by phone, on December 31, 2026:
request, call and callback. The other errands, the name check, and changing a booking on the callback are tested in
text and against a stand-in for Twilio, not yet on a real call. It only ever calls our own practice
businesses, never a real one.

## Try it

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```sh
uv sync
uv run hold-my-call demo                          # one gym call, no key needed
uv run hold-my-call demo --situation table_too_late # pick another situation
uv run hold-my-call eval                          # all 53 outgoing situations
uv run pytest                                     # tests, no key needed
```

Without a key, a small keyword stand-in plays the agent. That shows the plumbing works, not how good
the agent is. To run the real one:

```sh
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run hold-my-call eval --claude                 # also runs 14 first calls and 5 callbacks
```

On December 31, 2026, Claude Opus 5.6 passed 62 of the 65 situations there were then, at about $1.10 a
run. The three failures have been worked on since, but the full set has not been run again yet.
The other side of those calls follows a script, so real people will be harder.

Add `--model` or `--effort` to compare settings. Transcripts, reply times and Claude's cost go to `reports/`.
On the phone, the server logs what Claude used for each call.
Claude Opus 5.6, the default, needs an account with 30-day data retention.

## Run it on the phone

This makes real calls and costs money: about $0.90 in Twilio charges per full run, plus Claude.
You need a Twilio account with Conversation Relay turned on, which trial accounts do not have, and
two US numbers: one for the agent and one for the practice businesses, which share it.

1. Give your computer a public address, for example with `ngrok http 8080`.
2. Set these environment variables. Keep the auth token out of git.

   | Variable | Value |
   | --- | --- |
   | `PUBLIC_HOST` | The public address without `https://` |
   | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | From the Twilio Console |
   | `AGENT_NUMBER`, `GYM_NUMBER` | Your two numbers, such as `+15125550100` |
   | `DAILY_CAP_USD` | Optional. No more calls once the day's estimate would pass it. The default is 5. |
   | `MAX_CALLS_PER_PERSON` | Optional. Calls one person can have made in a day. The default is 3. |
   | `GYM_SITUATION` | Optional. Which script the gym follows. The default is `sales_pitch`. |
   | `AGENT_VOICE`, `GYM_VOICE` | Optional. [Google voices](https://www.twilio.com/docs/voice/twiml/say/text-speech), such as `en-US-Chirp3-HD-Aoede`. |
   | `TURN_DETECTION` | Optional. `0` goes back to a fixed wait after each line, to compare on a real call. |
   | `DATABASE` | Optional. File for finished calls and the day's spending. The default is `hold_my_call.db`. |
   | `TIME_ZONE` | Optional. What "today" and "Friday" mean. The default is `America/Chicago`. |

3. In the Twilio Console, set each number's "A call comes in" webhook, using POST:
   - Agent number: `https://PUBLIC_HOST/voice/incoming`
   - Gym number: `https://PUBLIC_HOST/voice/gym`
4. Run `uv run hold-my-call serve`, then `uv run hold-my-call ready` in a second terminal. It checks
   your numbers, balance, address and Claude sign-in without calling anyone.
5. Call the agent number. Say "demo" to use made-up details.
6. To follow the call as text, open `https://PUBLIC_HOST` and enter the six-digit code the agent
   reads out. The page shows a first name only, no phone numbers, and just the end of a member or
   confirmation number. A code works for a day, and
   anyone who has it can read that call.

A full run counts as $1.25 towards the daily cap: $0.25 for answering you and $1 for the rest. The
default allows 4 a day. Raise both limits if other people will be testing: `fly.toml` allows 12 runs.

Callers outside the US can use it too. They are not rung back, and read the result on the page.

## Host it

`Dockerfile` and `fly.toml` run it on [Fly.io](https://fly.io). Run one server only, because calls in
progress are kept in memory. If it restarts during a call, it rings the person back to say so. Finished
calls and the day's spending survive a restart. Phone numbers are deleted from the
file once a call is reported. If nobody answers the callback, it tries once more a minute later.

To get an email when the site goes down, set the GitHub variable `MONITOR_URL` to its `/health` address.

## How it stays inside your limits

You set the limits first. Then plain code, not the model, enforces them.

| Check | What it does |
| --- | --- |
| Offers | The agent must ask before accepting anything. Code compares it with your limits, using the times and amounts they actually said. |
| Costs | Fees add up over the call, "per person" is multiplied, and a price by the hour is refused because it has no total. |
| Orders | The restaurant must read back every item, the count, the total and a clock time. Extras are refused. |
| Speech | Each sentence is checked before it is spoken. A yes to an offer that is not cleared is replaced. |
| Proof | "Cancelled" needs a confirmation number and a date they really gave. "Booked" needs them to say so, at the agreed time and price. |
| Consent | The request is read back, and only a clear yes starts the call and the callback. |
| Trying again | It offers another call only when it is certain nothing was booked, so it can't book twice. The new limits are read back and need a new yes. |
| Privacy | A business hears only what it needs. Your limit, your phone number and what you find hard are blocked. A card number said in one go is removed before the model sees it. |
| Who hears the result | The callback asks if it is speaking with you, and needs a plain yes, before it says anything. Voicemail only hears "please call me back", and ringing back gives you the result. |
| Dialing | Only the practice number and a caller who agreed to a callback can be phoned, with a daily spending cap. |

It does not take food orders when someone has an allergy, and the live page hides why someone is
seeing a doctor when the agent repeats it word for word.

The speech and privacy checks work on phrases, so unusual words could still slip past them. If a yes
does, the result you hear is still based on the other checks. The name check takes the word of whoever
answers, and does not prove who they are. The spending cap uses an estimate, not Twilio's bill.

## Where things are

| File in `src/hold_my_call` | Purpose |
| --- | --- |
| `intake.py` | The first call: takes the request and reads it back |
| `callback.py`, `privacy.py` | Checking who has answered, and what must never be said, passed on or shown |
| `follow_up.py` | The callback when a booking fell through: what to change, then another call |
| `errand.py`, `errands.py` | What every errand shares, and the list of errands |
| `agent.py`, `booking.py`, `order.py` | The gym, booking and food order agents, with their checks |
| `tool_agent.py` | Turn handling shared by every agent |
| `server.py`, `relay.py`, `calls.py` | Twilio webhooks, one live call, and linking the three calls |
| `live.py`, `live.html` | The page that shows a call as it happens |
| `limits.py`, `times.py`, `speech.py` | Offers, clock times and numbers, as people say them |
| `dialing.py`, `store.py` | Who may be called, spending, and finished calls |
| `caller.py` | The practice caller for the first call, with 14 first calls and 5 callbacks |
| `gym.py`, `business.py`, `kitchen.py` | The practice businesses |
| `scenarios.py`, `simulate.py` | The 53 outgoing situations, and how all 72 are scored |
| `brain.py`, `offline.py` | Claude, recorded replies and the keyword stand-in |
| `ready.py` | The check before a real call |

## License

[MIT](LICENSE)
