# Hold My Call

A phone agent that makes the annoying call for you. Tell it "cancel my gym membership" and it phones
the gym, gets through the menu and the sales pitch, then calls you back with the result.

**Status:** text version. The agent talks to a mock gym in text. Phone calls through Twilio come
next. No real business is ever called.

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

Add `--model` or `--effort` to compare settings. Transcripts and reply times go to `reports/`.
Claude Opus 5.6, the default, needs an account with 30-day data retention.

## How it stays inside your limits

You set the limits first: the most you will pay, and whether a free period, discount or pause is
acceptable. Then plain code, not the model, enforces them.

| Check | What it does |
| --- | --- |
| Offers | The agent must ask before accepting anything. Code compares it with your limits and with the amount the rep actually said. |
| Speech | Words that sound like a yes to an uncleared offer are replaced before they are spoken. |
| Proof | A cancellation counts only with a confirmation number the rep really gave. |
| Dialing | Only the mock gym and a caller who agreed to a callback can be phoned. US numbers only, with a daily spending cap. |

The speech check matches common phrases, so unusual wording could slip past it. The dialing rules
are tested but not connected to anything yet, because this version makes no calls.

## Where things are

| File in `src/hold_my_call` | Purpose |
| --- | --- |
| `agent.py` | The agent's instructions, tools and turn handling |
| `limits.py`, `dialing.py` | The checks above |
| `gym.py` | The mock gym's menu, rep and account record |
| `scenarios.py`, `simulate.py` | The 12 situations and how they are scored |
| `brain.py`, `offline.py` | Claude, recorded replies and the keyword stand-in |

## License

[MIT](LICENSE)
