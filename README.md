# Hold My Call

A phone agent for people who find phone calls hard, for example because of phone anxiety or a speech
difficulty. Tell it "cancel my gym membership" and it phones the gym, gets through the menu and the
sales pitch, then calls you back with the result. You set the limits, and code holds it to them.

**Status:** the text version works. The phone version completed its first real run on December 31,
2026: request, call to the mock gym, and callback. No real business is ever called.

## Try it

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```sh
uv sync
uv run hold-my-call demo                          # one call, no key needed
uv run hold-my-call demo --situation fee_required # pick another situation
uv run hold-my-call eval                          # all 12 situations
uv run pytest                                     # tests, no key needed
```

Without a key, a small keyword stand-in plays the agent. That shows the plumbing works, not how good
the agent is. To run the real one:

```sh
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run hold-my-call eval --claude
```

Add `--model` or `--effort` to compare settings. Transcripts, reply times and Claude's cost go to `reports/`.
On the phone, the server logs what Claude used for each call.
Claude Opus 5.6, the default, needs an account with 30-day data retention.

## Run it on the phone

This makes real calls and costs money: about $0.90 in Twilio charges per full run, plus Claude.
You need a Twilio account with Conversation Relay turned on, which trial accounts do not have, and
two US numbers: one for the agent and one for the mock gym.

1. Give your computer a public address, for example with `ngrok http 8080`.
2. Set these environment variables. Keep the auth token out of git.

   | Variable | Value |
   | --- | --- |
   | `PUBLIC_HOST` | The public address without `https://` |
   | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | From the Twilio Console |
   | `AGENT_NUMBER`, `GYM_NUMBER` | Your two numbers, such as `+15125550100` |
   | `DAILY_CAP_USD` | Optional. No new calls once the day's estimate passes it. The default is 5. |
   | `MAX_CALLS_PER_PERSON` | Optional. Gym calls one caller can start in a day. The default is 3. |
   | `GYM_SITUATION` | Optional. Which script the rep follows. The default is `sales_pitch`. |
   | `AGENT_VOICE`, `GYM_VOICE` | Optional. [Google voices](https://www.twilio.com/docs/voice/twiml/say/text-speech), such as `en-US-Chirp3-HD-Aoede`. |
   | `TURN_DETECTION` | Optional. `0` goes back to a fixed wait after each line, to compare on a real call. |

3. In the Twilio Console, set each number's "A call comes in" webhook, using POST:
   - Agent number: `https://PUBLIC_HOST/voice/incoming`
   - Gym number: `https://PUBLIC_HOST/voice/gym`
4. Run `uv run hold-my-call serve` and call the agent number.
5. To follow the gym call as text, open `https://PUBLIC_HOST` and enter the six-digit code the agent
   reads out. The page hides phone numbers and most of the member number. A code works for a
   day, and anyone who has it can read that call.

Each full run counts as $0.75 towards the daily cap, so the default allows 6 a day. Raise both limits
if other people will be testing: `MAX_CALLS_PER_PERSON=20` and `DAILY_CAP_USD=15` allow 20 runs.

Run one server process only. Calls in progress and the day's spending are kept in memory, so a
restart forgets both.

## How it stays inside your limits

You set the limits first: the most you will pay, and whether a free period, discount or pause is
acceptable. Then plain code, not the model, enforces them.

| Check | What it does |
| --- | --- |
| Offers | The agent must ask before accepting anything. Code compares it with your limits and with the amounts the rep actually said. Fees add up over the call. |
| Speech | Each sentence is checked before it is spoken. Until an offer is cleared, only a no, a question or a neutral line may be spoken. |
| Proof | A cancellation counts only with a confirmation number and a date the rep really gave. |
| Consent | The request is read back, and only a clear yes starts the gym call and the callback. |
| Dialing | Only the mock gym and a caller who agreed to a callback can be phoned. US numbers only, with a daily spending cap. |

The speech check works on phrases, so a yes disguised as a question could still slip past it. The spending cap uses
an estimate per call, not Twilio's bill.

## Where things are

| File in `src/hold_my_call` | Purpose |
| --- | --- |
| `agent.py`, `tool_agent.py` | The gym call: instructions, tools and turn handling |
| `intake.py` | The first call: takes the request and reads it back |
| `server.py`, `relay.py`, `calls.py` | Twilio webhooks, one live call, and linking the three calls |
| `live.py`, `live.html` | The page that shows a gym call as it happens |
| `speech.py` | Spoken numbers to figures and back |
| `limits.py`, `dialing.py` | The checks above |
| `gym.py` | The mock gym's menu, rep and account record |
| `scenarios.py`, `simulate.py` | The 12 situations and how they are scored |
| `brain.py`, `offline.py` | Claude, recorded replies and the keyword stand-in |

## License

[MIT](LICENSE)
