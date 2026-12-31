"""Would a real call work right now? Checks every part without calling anyone."""

from collections.abc import Callable

import anthropic
import httpx2

from .server import Settings, twilio_client

LOW_BALANCE_USD = 3


class NotReady(Exception):
    pass


def need(true: object, problem: str) -> None:
    if not true:
        raise NotReady(problem)


def checks(settings: Settings) -> list[tuple[str, Callable[[], str]]]:
    """Each check returns what it found, or raises."""
    twilio = twilio_client(settings)
    base = f"https://{settings.public_host}"

    def account() -> str:
        found = twilio.api.accounts(settings.account_sid).fetch()
        need(found.status == "active" and found.type == "Full", f"{found.type}, {found.status}")
        return "full account, active"

    def balance() -> str:
        usd = float(twilio.balance.fetch().balance)
        need(usd >= LOW_BALANCE_USD, f"only ${usd:.2f} left")
        return f"${usd:.2f} left"

    def webhook(number: str, path: str) -> Callable[[], str]:
        def check() -> str:
            found = twilio.incoming_phone_numbers.list(phone_number=number, limit=1)
            need(found, "this account does not own the number")
            need(found[0].voice_url == base + path, f"points to {found[0].voice_url}")
            need(found[0].voice_method == "POST", "must use POST")
            return "points here"

        return check

    def server() -> str:
        answer = httpx2.get(f"{base}/health", timeout=10)
        need(answer.status_code == 200, f"answered {answer.status_code}")
        return "reachable from the internet"

    def page() -> str:
        # Browsers get ngrok's warning first, so ask the way a browser does.
        agent = {"User-Agent": "Mozilla/5.0 Chrome/140.0 Safari/537.36"}
        text = httpx2.get(base, headers=agent, timeout=10).text
        need("Hold My Call" in text, "visitors see another page first, such as ngrok's warning")
        return "opens directly"

    def claude() -> str:
        # Only a real request shows whether there is credit left. It costs far less than a cent.
        anthropic.Anthropic().messages.create(
            model=settings.model, max_tokens=16, messages=[{"role": "user", "content": "Say ok."}]
        )
        return f"{settings.model} answers"

    return [
        ("Twilio account", account),
        ("Twilio balance", balance),
        ("Agent number", webhook(settings.agent_number, "/voice/incoming")),
        ("Practice number", webhook(settings.gym_number, "/voice/gym")),
        ("Server", server),
        ("Live page", page),
        ("Claude", claude),
    ]


def main() -> int:
    failed = 0
    for name, check in checks(Settings.from_env()):
        try:
            print(f"ok   {name}: {check()}")
        except Exception as problem:  # report every problem, not just the first
            failed += 1
            print(f"FIX  {name}: {str(problem).splitlines()[0] or type(problem).__name__}")
    print("\nReady." if not failed else f"\nNot ready: {failed} to fix.")
    return int(bool(failed))
