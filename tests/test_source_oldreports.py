"""Tests for the old laboratory reports in the physics source. Made-up reports only: no network."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from archived.sources import oldreports as O
from archived.sources.astronomy import AstronomySource
from archived.sources.ciphers import USER_AGENT
from archived.sources.physics import PhysicsSource

FILLER = " The counters were placed in a lead house and read every hour for ten days, and the runs were repeated twice with a second source."
WIKI_DONE = {"listed_on": "2026-12-20", "queue": [], "seen": []}


def row(n: int, text: str = "The count doubled for an hour. This unexplained increase was seen twice.", **kw):
    return {"osti_id": str(n), "title": "COUNTING RATE OF Ru$sup 10$$sup 3$ AT 2 MEV", "description": text + FILLER,
            "publication_date": "1959-03-01T00:00:00Z", "subjects": ["PHYSICS", "NEUTRONS"], "journal_name": "", **kw}


class Archive:
    """Serves made-up rows page by page for the first window, nothing for the second."""

    def __init__(self, rows, answer=None):
        self.rows, self.answer, self.calls = rows, answer, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.answer is not None:
            return self.answer
        q = request.url.params
        page, size = int(q["page"]), int(q["rows"])
        rows = self.rows if q["publication_date_start"] == O.WINDOWS[0][0] else []
        return httpx.Response(200, json=rows[(page - 1) * size: page * size])


def make(handler, day=date(2026, 12, 20)):
    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": USER_AGENT})
    return PhysicsSource(client=client, sleep=lambda s: None, min_interval=0, today=lambda: day)


def test_a_report_becomes_a_readable_record():
    web = Archive([row(7)])
    src = make(web)
    (rec,), state = src.fetch(10, WIKI_DONE)
    assert (rec.source, rec.source_id, rec.year) == ("physics", "osti:7", 1959)
    assert rec.title == "Counting rate of Ru¹⁰³ at 2 MeV" and rec.link == "https://www.osti.gov/biblio/7"
    assert rec.extra["open_text"] == "This unexplained increase was seen twice." and rec.category == O.CATEGORY
    assert src.prefilter(rec) == (True, "an old report that saw something it could not explain")
    sent = web.calls[0]
    assert sent.headers["accept"] == "application/json" and sent.headers["user-agent"] == USER_AGENT
    assert "unexplained" in sent.url.params["q"]
    json.dumps(state)


def test_the_archive_is_read_once_and_again_only_after_the_refresh_time():
    web = Archive([row(1)])
    _, state = make(web).fetch(10, WIKI_DONE)
    n = len(web.calls)
    assert make(web).fetch(10, state)[0] == [] and len(web.calls) == n
    later = {**state, "listed_on": "2027-06-01"}
    assert make(web, date(2027, 6, 1)).fetch(10, later)[0] == [] and len(web.calls) > n  # asked again, nothing new


def test_a_small_limit_goes_on_where_it_stopped():
    web = Archive([row(n) for n in range(1, 151)])
    state, got = WIKI_DONE, []
    for _ in range(4):
        recs, state = make(web).fetch(40, state)
        got += [r.source_id for r in recs]
    assert got == [f"osti:{n}" for n in range(1, 151)]


@pytest.mark.parametrize("text, kept", [
    ("The origin of these lines is unknown.", True),
    ("No satisfactory explanation has been found.", True),
    ("Two unidentified lines were seen.", True),
    ("The peak cannot be explained by recoil.", False),  # a model that does not fit, nothing strange
    ("The result is not yet understood.", False),
    ("The rate agrees with theory.", False),
    ("This explains the puzzling result of 1950.", False),
    ("The previously unexplained peak is due to recoil.", False),
    ("About 3 kg of coolant is unaccounted for and a leak is likely.", False),
])
def test_the_report_must_say_it_was_stumped(text, kept):
    assert bool(make(Archive([row(1, text)])).fetch(5, WIKI_DONE)[0]) is kept


@pytest.mark.parametrize("change", [
    {"title": "QUARTERLY PROGRESS REPORT"}, {"title": "FUEL ELEMENT FAILURES"}, {"subjects": ["BIOLOGY AND MEDICINE"]},
    {"publication_date": "1988-01-01"}, {"publication_date": None}, {"osti_id": "x"}, {"title": ""}])
def test_plant_paper_patients_and_broken_rows_are_left_out(change):
    assert make(Archive([row(1, **change)])).fetch(5, WIKI_DONE)[0] == []


@pytest.mark.parametrize("title, text, kept", [
    ("ODD RADON IN RAINWATER", "The high reading cannot be explained.", True),  # nature: plain doubt is enough
    ("ODD RADON IN RAINWATER", "The high reading is difficult to explain.", False),
    ("A MODEL OF RADON IN RAINWATER", "The high reading cannot be explained.", False),
    ("THERMAL CONDUCTIVITY OF A URANIUM ALLOY", "This unexplained increase was seen twice.", False),
])
def test_routine_lab_work_is_not_a_mystery(title, text, kept):
    assert bool(make(Archive([row(1, text, title=title)])).fetch(5, WIKI_DONE)[0]) is kept


def test_reports_about_the_sky_go_to_astronomy_and_the_rest_to_physics():
    rows = [row(1, title="COSMIC RAY BURST OVER A BALLOON"), row(2)]
    got, _ = make(Archive(rows)).fetch(5, WIKI_DONE)
    assert [r.source_id for r in got] == ["osti:2"]
    client = httpx.Client(transport=httpx.MockTransport(Archive(rows)))
    sky = AstronomySource(client=client, sleep=lambda s: None, min_interval=0, today=lambda: date(2026, 12, 20))
    (rec,), _ = sky.fetch(1, WIKI_DONE)
    assert (rec.source, rec.source_id, rec.category) == ("astronomy", "osti:1", O.CATEGORY)
    assert sky.prefilter(rec)[0] and "never invent a later result" in sky.scoring_context(rec)


@pytest.mark.parametrize("answer", [httpx.Response(200, text="<records/>"), httpx.Response(200, json={}), httpx.Response(403)])
def test_a_bad_answer_is_noted_and_the_place_is_kept(answer):
    recs, state = make(Archive([], answer)).fetch(5, WIKI_DONE)
    assert recs == [] and "osti" in state["last_errors"]["old_reports"]
    assert len(make(Archive([row(1)])).fetch(5, state)[0]) == 1


def test_old_reports_get_their_own_scoring_notes_and_the_others_keep_theirs():
    src = make(Archive([row(1)]))
    (rec,), _ = src.fetch(5, WIKI_DONE)
    assert "never invent a later result" in src.scoring_context(rec)
    rec.extra["origin_source"] = "wikipedia"
    assert src.guidance[0] in src.scoring_context(rec) and "never invent a later result" not in src.scoring_context(rec)
    assert "open_text" in src.code_signals(rec)


def test_typing_marks_become_plain_text():
    assert O.plain_marks("BS>10/sup -42/ cm/sup 2/ of $gamma$ rays in CO<sub>2</sub> (auth)") == "10⁻⁴² cm² of gamma rays in CO₂"
    assert O.plain_marks("H$sub n$O") == "H_nO"
    assert O.plain_title("THE FARADAY EFFECT IN RaE AND He") == "The Faraday effect in RaE and He"
