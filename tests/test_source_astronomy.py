"""Astronomy: old reports, open questions and the star plates in one topic. No network."""

from __future__ import annotations

from pathlib import Path

import pytest

from archived.models import SOURCES, RawRecord
from archived.sources import get_source
from archived.sources.astronomy import OPEN_QUESTION, AstronomySource, is_plate
from archived.sources.base import SourceUnavailable
from archived.sources.physics import PhysicsSource

SEEDS = Path(__file__).resolve().parents[1] / "archived" / "sources" / "data"
STAR = RawRecord(source="astronomy", source_id="KIC 1", title="Star 1", year=1890, link="https://example.org/1", category="dimming")


class Plates:
    """Stands in for the plate list: hands out stars and remembers what it was asked."""

    def __init__(self, stars=(), error=None):
        self.stars, self.error, self.asked = list(stars), error, []

    def fetch(self, limit, state):
        self.asked.append((limit, dict(state)))
        if self.error:
            raise self.error
        return self.stars[:limit], {"emitted": [s.source_id for s in self.stars[:limit]]}


@pytest.fixture
def reports(monkeypatch):
    """What the report and article half returns, without any network."""
    def use(result):
        def fetch(self, limit, state):
            if isinstance(result, Exception):
                raise result
            return list(result), {**state, "seen": ["a"]}
        monkeypatch.setattr(PhysicsSource, "fetch", fetch)
    return use


def test_it_is_a_topic_and_sky_plates_is_not():
    assert get_source("astronomy").name == "astronomy"
    assert "astronomy" in SOURCES and "skyplates" not in SOURCES


def test_plates_only_fill_what_the_reports_leave(reports):
    report = RawRecord(source="astronomy", source_id="osti:1", title="Burst", year=1958, link="https://example.org/2")
    reports([report])
    plates = Plates([STAR])
    got, state = AstronomySource(plates=plates).fetch(2, {})
    assert got == [report, STAR] and plates.asked == [(1, {})]
    assert state == {"seen": ["a"], "plates": {"emitted": ["KIC 1"]}}
    assert AstronomySource(plates=plates).fetch(1, state)[0] == [report] and len(plates.asked) == 1


def test_the_old_sky_plate_place_is_carried_over(reports):
    reports([])
    plates = Plates([STAR])
    AstronomySource(plates=plates).fetch(1, {"emitted": ["KIC 9"]})
    assert plates.asked == [(1, {"emitted": ["KIC 9"]})]


def test_one_half_being_down_does_not_stop_the_other(reports):
    reports(SourceUnavailable("reports down"))
    assert AstronomySource(plates=Plates([STAR])).fetch(2, {})[0] == [STAR]
    with pytest.raises(SourceUnavailable, match="reports down"):
        AstronomySource(plates=Plates(error=SourceUnavailable("plates down"))).fetch(2, {})


def test_each_kind_is_read_by_its_own_half():
    src = get_source("astronomy")
    questions, stars = src.import_file(SEEDS / "astronomy_seed.json"), src.import_file(SEEDS / "skyplates_seed.json")
    assert questions and stars
    assert not any(map(is_plate, questions)) and all(map(is_plate, stars))
    assert {r.source for r in questions + stars} == {"astronomy"}
    assert {r.category for r in questions} == {OPEN_QUESTION}
    assert all(src.prefilter(r)[0] for r in questions)
    assert src.scoring_context(stars[0]) == src.plates.scoring_context(stars[0]) != src.scoring_context(questions[0])
    assert "Source: astronomy" in src.scoring_context(questions[0])
