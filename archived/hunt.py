"""The hunt: which scored records are worth chasing, read from the scores they already have.

The page has the same rule in index.html (BoardView); tests/test_server.py holds the two together.
Nothing here changes a score.
"""

from __future__ import annotations

from typing import Any, Mapping

HUNT = {"worth": 50, "crowded": 75}
NOW = 30  # solvable_now below this: worth keeping, but for a stronger model ("later" on the page)


def _num(row: Mapping[str, Any], key: str) -> float:
    value = row.get(key)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def worth(row: Mapping[str, Any]) -> float:
    """The best thing a win brings: money, credit or use. An old patent counts on money alone."""
    money = max(_num(row, "payout"), _num(row, "market"))
    return money if row.get("source") == "patents" else max(money, _num(row, "recognition"), _num(row, "impact"))


def in_hunt(row: Mapping[str, Any]) -> bool:
    """Worth winning and not crowded, however hard. What the user starred or marked stays."""
    if row.get("starred") is True or (row.get("status") or "new") != "new":
        return True
    return worth(row) >= HUNT["worth"] and _num(row, "crowded") <= HUNT["crowded"]


def is_later(row: Mapping[str, Any]) -> bool:
    """Worth winning, but today's tools barely move it: kept, and tagged."""
    now = row.get("solvable_now")
    return (isinstance(now, (int, float)) and not isinstance(now, bool) and now < NOW
            and worth(row) >= HUNT["worth"])
