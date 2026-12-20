"""Astronomy. Three places, in this order:

1. Forgotten reports about the sky, 1940s to 1975 (``oldreports``): something was seen in the sun,
   the stars, cosmic rays or the ionosphere, and the report says nobody could explain it.
2. Wikipedia's "Unsolved problems in astronomy" (CC BY-SA 4.0): the known open questions.
3. Harvard's scanned glass plates (``skyplates``): stars that faded or flared over a century.

Each kind keeps its own checks and scoring hints: a star with a light curve is judged by the plate
module, an old report and an open question the way the physics topic judges them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import RawRecord
from . import oldreports
from .base import SourceUnavailable
from .physics import PhysicsSource
from .skyplates import SkyplatesSource

OPEN_QUESTION = "open question"
PLATE_CATEGORIES = ("dimming", "variable", "outburst", "vanishing", "other")


def is_plate(rec: RawRecord) -> bool:
    """A star from the plate list or a star catalog, not a report or an article."""
    return not (rec.extra or {}).get("origin_source") and not rec.source_id.startswith(("osti:", "enwiki:"))


class AstronomySource(PhysicsSource):
    name = "astronomy"
    categories = (oldreports.CATEGORY, OPEN_QUESTION, *PLATE_CATEGORIES)
    sky = True
    topics = (("Unsolved problems in astronomy", OPEN_QUESTION),)
    picks = ()
    guidance = (
        "Source: astronomy (open questions about the sky).",
        *(g for g in PhysicsSource.guidance if not g.startswith("Source:")),
    )

    def __init__(self, *args: Any, plates: SkyplatesSource | None = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.plates = plates or SkyplatesSource()

    def fetch(self, limit: int, state: dict[str, Any]) -> tuple[list[RawRecord], dict[str, Any]]:
        state = json.loads(json.dumps(state or {}))  # private, JSON-safe copy
        if "emitted" in state:  # kept by the app when the plates were a topic of their own
            state = {"plates": state}
        plates = state.pop("plates", {})
        out: list[RawRecord] = []
        failed: SourceUnavailable | None = None
        try:
            out, state = super().fetch(limit, state)
        except SourceUnavailable as e:
            failed = e
        if len(out) < limit:
            try:
                more, plates = self.plates.fetch(limit - len(out), plates)
                out += more
            except SourceUnavailable as e:
                if not out and failed:
                    raise failed from e
                state["last_errors"] = {**(state.get("last_errors") or {}), "plates": str(e)}
        if failed and not out:
            raise failed
        state["plates"] = plates
        return out, state

    def import_file(self, path: Path) -> list[RawRecord]:
        """A list of reports or articles (source_id "osti:..." or "enwiki:..."), or a star catalog in
        any format the plate module reads (JSON, CSV, VizieR TSV)."""
        path = Path(path)
        if path.suffix.lower() in (".json", ".jsonl", ".ndjson", ".csv"):
            text = path.read_text(encoding="utf-8")
            if '"osti:' in text or '"enwiki:' in text or text.startswith("source_id,") and "ra_deg" not in text.split("\n", 1)[0]:
                return super().import_file(path)
        return self.plates.import_file(path)

    def prefilter(self, rec: RawRecord) -> tuple[bool, str]:
        return self.plates.prefilter(rec) if is_plate(rec) else super().prefilter(rec)

    def code_signals(self, rec: RawRecord) -> dict[str, Any]:
        return self.plates.code_signals(rec) if is_plate(rec) else super().code_signals(rec)

    def scoring_context(self, rec: RawRecord) -> str:
        return self.plates.scoring_context(rec) if is_plate(rec) else super().scoring_context(rec)

    def default_payoff(self, rec: RawRecord) -> str:
        return self.plates.default_payoff(rec) if is_plate(rec) else super().default_payoff(rec)


SOURCE = AstronomySource()
