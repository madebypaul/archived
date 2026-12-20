"""Tests for the physics and medicine sources. Made-up pages only: no network (httpx.MockTransport)."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from archived.models import BY_NAME_ONLY, PAYOFF, RawRecord
from archived.pipeline import stages
from archived.sources import get_source
from archived.sources import wikitopics as T
from archived.sources.base import SourceUnavailable
from archived.sources.medicine import MedicineSource
from archived.sources.physics import PhysicsSource

BOTH = (PhysicsSource, MedicineSource)
PAGES = {
    "Odd glow": {"pageid": 1, "extract": "The odd glow is a light over a hill. It was first reported in 1905. Its cause is unknown."},
    "Old pointer": {"pageid": 2, "extract": "", "redirect": True},
    "Glow (disambiguation)": {"pageid": 3, "extract": "Glow may refer to:", "pageprops": {"disambiguation": ""}},
    "Hill Observatory": {"pageid": 4, "extract": "Hill Observatory studies lights."},
}


class FakeWiki:
    def __init__(self, down: bool = False):
        self.down, self.calls = down, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.down:
            raise httpx.ConnectError("offline", request=request)
        q = request.url.params
        if q.get("list") == "categorymembers":
            first = len([c for c in self.calls if c.url.params.get("list")]) == 1
            titles = [*PAGES, "List of glows"] if first else ["Odd glow"]
            return httpx.Response(200, json={"query": {"categorymembers": [{"title": t} for t in titles]}})
        wanted = q["titles"].split("|")
        return httpx.Response(200, json={"query": {"pages": [
            {"title": t, "fullurl": f"https://en.wikipedia.org/wiki/{t.replace(' ', '_')}", **PAGES[t]} for t in wanted]}})


def make(cls, handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": T.USER_AGENT})
    return cls(client=client, sleep=lambda s: None, min_interval=0, today=lambda: date(2026, 12, 20), **kw)


@pytest.mark.parametrize("cls", BOTH)
def test_registered_with_its_own_label(cls):
    src = get_source(cls.name)
    assert isinstance(src, cls) and src.default_payoff(RawRecord(cls.name, "x", "t", None, "https://example.org/x")) in PAYOFF
    assert {c for _, c in src.topics} <= set(src.categories)


@pytest.mark.parametrize("cls", BOTH)
def test_fetch_reads_each_page_once_and_says_who_is_asking(cls):
    web = FakeWiki()
    src = make(cls, web)
    recs, state = src.fetch(50, {})
    assert [r.title for r in recs] == list(PAGES)  # the list page is never queued
    assert recs[0].year == 1905 and recs[0].source_id == "enwiki:1" and recs[0].extra["open_text"] == "Its cause is unknown."
    assert {c.headers["user-agent"] for c in web.calls} == {T.USER_AGENT}
    json.dumps(state)
    n = len(web.calls)
    again, _ = src.fetch(50, state)
    assert again == [] and len(web.calls) == n  # nothing new until the list is due again


def test_prefilter_keeps_the_question_and_drops_the_rest():
    src = make(PhysicsSource, FakeWiki())
    got = {r.title: src.prefilter(r) for r in src.fetch(50, {})[0]}
    assert got["Odd glow"][0]
    assert [t for t, (ok, _) in got.items() if not ok] == ["Old pointer", "Glow (disambiguation)", "Hill Observatory"]
    assert "another page" in got["Old pointer"][1]


@pytest.mark.parametrize("cls", BOTH)
def test_offline_uses_the_verified_seed_then_says_it_is_used_up(cls):
    src = make(cls, FakeWiki(down=True))
    recs, state = src.fetch(500, {})
    assert len(recs) >= 12 and state["offline_fallback_on"] == "2026-12-20"
    for r in recs:
        assert r.extra["verified_url"] == r.link and r.extra["verified_on"] and r.excerpt and r.category in src.categories
        assert src.prefilter(r)[0], r.title
    with pytest.raises(SourceUnavailable):
        src.fetch(500, state)


@pytest.mark.parametrize("text, want", [
    ("It was first reported in 1905.", (1905, False)),
    ("It was first seen on 19 May 1780 in the north.", (1780, False)),
    ("It was first described in the 1950s, and defined in 1990.", (1950, True)),
    ("A 1957 case. It was reported in 1996 again.", (None, False)),  # a later report is not the first
    ("It struck the town in 2022.", (None, False)),
    ("No date here.", (None, False)),
])
def test_first_year_only_when_the_page_says_first(text, want):
    assert T.first_year("Odd glow", text, [], 2026)[:2] == want


def test_year_in_the_title_wins():
    assert T.first_year("Dancing plague of 1518", "It was reported in 1600.", [], 2026)[0] == 1518


def test_all_leaves_out_the_by_name_only_sources():
    names = [s.name for s in stages._sources_for_run(None)]
    assert names and not set(names) & set(BY_NAME_ONLY)
    assert [s.name for s in stages._sources_for_run("skyplates")] == ["skyplates"]


def test_import_refuses_bad_rows(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps([{"source_id": "a", "title": "t", "link": "javascript:alert(1)"}]), encoding="utf-8")
    with pytest.raises(ValueError):
        PhysicsSource().import_file(p)


def test_sky_plates_stay_off_the_board_until_asked_for():
    from archived import cli, ranking

    def sources(*argv):
        return cli._rank_inputs(cli.build_parser().parse_args(["top", *argv]))[1]["sources"]

    assert "skyplates" not in sources() and "physics" in sources()
    assert sources("--source", "skyplates") == ["skyplates"]
    assert not sources("--starred") and not sources("--search", "x")
    assert ranking.weights_payload()["by_name_only"] == list(BY_NAME_ONLY)
