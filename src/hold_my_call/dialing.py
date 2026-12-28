"""Who the agent may phone, how often, and how much it may spend in a day."""

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime

# +1 is shared with Canada and the Caribbean, where calls cost more. These are not US area codes.
_NON_US = set(
    "204 226 236 249 250 257 263 289 306 343 354 365 367 368 382 403 416 418 428 431 437 438 450 "
    "460 468 474 506 514 519 537 548 568 579 581 584 587 600 604 613 639 647 672 683 705 709 742 "
    "753 778 780 782 807 819 825 867 873 879 902 905 "
    "242 246 264 268 284 345 441 473 649 658 664 721 758 767 784 809 829 849 868 869 "
    "876 900".split()
)


class DialRefused(Exception):
    pass


def is_us_number(number: str) -> bool:
    match = re.fullmatch(r"\+1([2-9]\d{2})[2-9]\d{6}", number)
    return bool(match) and match.group(1) not in _NON_US


class DialPolicy:
    """Only two destinations exist: our mock gym, and a caller who agreed to a callback."""

    def __init__(
        self,
        gym_number: str,
        max_calls_per_person: int = 3,
        daily_cap_usd: float = 5.0,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ):
        self.gym_number = gym_number
        self.max_calls_per_person = max_calls_per_person
        self.daily_cap_usd = daily_cap_usd
        self._today = today
        self._day = today()
        self._spent = 0.0
        self._calls: dict[str, int] = defaultdict(int)

    def authorize(self, to: str, caller: str, callback_consent: bool, estimated_usd: float) -> None:
        """Raise DialRefused, or reserve the estimated cost and allow the call."""
        if estimated_usd < 0:
            raise ValueError("estimated_usd cannot be negative")
        if self._today() != self._day:
            self._day, self._spent = self._today(), 0.0
            self._calls.clear()
        if not is_us_number(caller):
            raise DialRefused("Only US callers are supported.")
        if to == caller:
            if not callback_consent:
                raise DialRefused("The caller did not agree to a callback.")
        elif to != self.gym_number:
            raise DialRefused("That number is not on the allowed list.")
        elif self._calls[caller] >= self.max_calls_per_person:
            raise DialRefused("This caller has reached today's limit.")
        if self._spent + estimated_usd > self.daily_cap_usd:
            raise DialRefused("Today's spending cap would be passed.")
        self._spent += estimated_usd
        if to == self.gym_number:
            self._calls[caller] += 1
