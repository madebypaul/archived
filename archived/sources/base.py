"""The contract every source implements. Each source module ends with:

    SOURCE = MySource()
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from archived.models import RawRecord


class Source(ABC):
    name: str = ""  # one of models.SOURCES
    categories: tuple[str, ...] = ()  # source-specific categories (may be empty)

    @abstractmethod
    def fetch(self, limit: int, state: dict[str, Any]) -> tuple[list[RawRecord], dict[str, Any]]:
        """Pull up to `limit` NEW records from the real source.

        `state` is this source's saved cursor (from the database; {} the first time).
        Return (records, new_state). Must never return invented records.
        Raise SourceUnavailable with a clear, actionable message when credentials
        or network access are missing.
        """

    @abstractmethod
    def import_file(self, path: Path) -> list[RawRecord]:
        """Load records from a local bulk file (CSV / JSON / JSONL / Parquet as documented)."""

    @abstractmethod
    def prefilter(self, rec: RawRecord) -> tuple[bool, str]:
        """Stage 0, free code filter. Return (keep, reason). Dropped records stay in the DB."""

    def outdated_drop(self, rec: RawRecord, drop_reason: str) -> bool:
        """Was this stored record dropped by a rule that has since been relaxed? If so, seeing the
        record again runs stage 0 on it once more. Default: drops are final."""
        return False

    def code_signals(self, rec: RawRecord) -> dict[str, Any]:
        """Facts code can compute without an LLM (prize_usd, has_wikipedia, github_repos, ...)."""
        return {}

    def scoring_context(self, rec: RawRecord) -> str:
        """Extra, source-specific guidance appended to the scorer's rubric for this record."""
        return ""

    def default_payoff(self, rec: RawRecord) -> str:
        """Best-guess PAYOFF label before scoring (one of models.PAYOFF)."""
        return "build"


class SourceUnavailable(RuntimeError):
    """Raised when a source cannot be reached (no credentials, blocked network...)."""
