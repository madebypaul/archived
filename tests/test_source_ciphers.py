"""Tests for the ciphers source. No network: every HTTP call goes to httpx.MockTransport
serving trimmed copies of real responses captured on 2026-12-20 (tests/fixtures/ciphers_*)."""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest

# Run from a plain checkout too (`pytest` without `pip install -e .`).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from archived.models import PAYOFF, RawRecord  # noqa: E402
from archived.sources import ciphers as C  # noqa: E402
from archived.sources import get_source  # noqa: E402
from archived.sources.base import Source, SourceUnavailable  # noqa: E402

FX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 12, 20)


def fx_json(name: str) -> dict:
    return json.loads((FX / name).read_text(encoding="utf-8"))


def fx_text(name: str) -> str:
    return (FX / name).read_text(encoding="utf-8")


class Recorder:
    """MockTransport handler that serves fixtures and records every request."""

    def __init__(self, wiki_fail: Exception | int | None = None, decode_fail: Exception | int | None = None,
                 first_429: bool = False, details_fail: int | None = None):
        self.requests: list[httpx.Request] = []
        self.details_fail = details_fail
        self.wiki_fail = wiki_fail
        self.decode_fail = decode_fail
        self.first_429 = first_429

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        params = dict(request.url.params)
        if host == "en.wikipedia.org":
            if isinstance(self.wiki_fail, Exception):
                raise self.wiki_fail
            if isinstance(self.wiki_fail, int):
                return httpx.Response(self.wiki_fail, text="blocked")
            if self.first_429:
                self.first_429 = False
                return httpx.Response(429, headers={"Retry-After": "7"}, text="You are making too many requests")
            return self._wiki(params)
        if host == "de-crypt.org":
            if isinstance(self.decode_fail, Exception):
                raise self.decode_fail
            if isinstance(self.decode_fail, int):
                return httpx.Response(self.decode_fail, text="blocked")
            assert params["x_status"] == "2" and params["x_record_type"] == "1"
            name = "ciphers_decode_list.html" if params.get("start") == "1" else "ciphers_decode_empty.html"
            return httpx.Response(200, text=fx_text(name), headers={"content-type": "text/html"})
        raise AssertionError(f"unexpected host {host}")

    def _wiki(self, params: dict) -> httpx.Response:
        assert params["format"] == "json" and params["maxlag"] == "5"
        if params.get("prop") == "revisions":
            body = fx_json("ciphers_wiki_lists.json")
        elif params.get("list") == "categorymembers":
            body = fx_json("ciphers_wiki_category_codes.json" if "codes" in params["cmtitle"]
                           else "ciphers_wiki_category_manuscripts.json")
        elif params.get("exsectionformat") == "wiki":
            if params["titles"] == "National Pigeon Service":
                body = fx_json("ciphers_wiki_fulltext_nps.json")
            else:
                body = {"query": {"pages": [{"title": params["titles"], "extract": ""}]}}
        elif "extracts" in params.get("prop", ""):
            if self.details_fail:
                return httpx.Response(self.details_fail, text="too many requests")
            body = fx_json("ciphers_wiki_details.json")
        else:
            raise AssertionError(f"unexpected wiki call {params}")
        return httpx.Response(200, json=body)

    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]


def make_source(handler: Recorder, sleeps: list | None = None, seed: Path | None = None) -> C.CiphersSource:
    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": C.USER_AGENT})
    return C.CiphersSource(
        client=client,
        sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
        wiki_min_interval=0,
        decode_min_interval=0,
        seed_path=seed or (FX / "ciphers_seed_small.json"),
        today=lambda: TODAY,
    )


# --------------------------------------------------------------------------- registry


def test_registry_returns_module_instance():
    src = get_source("ciphers")
    assert src is C.SOURCE
    assert isinstance(src, Source)
    assert src.name == "ciphers"
    assert set(src.categories) == {"cipher", "manuscript", "inscription", "script", "archival"}


# ---------------------------------------------------------------------------- parsers


@pytest.mark.parametrize(
    "text,plain,expected",
    [
        ("1897", True, (1897, False)),
        ("1400s (15th century)", True, (1400, True)),
        ("179–180", True, (179, True)),
        ("1500s (16th century) (?)", True, (1500, True)),
        ("17th century", True, (1600, True)),
        ("1950(?)", True, (1950, True)),
        ("{{circa|1800|1450 BCE}}; the sign values", False, (-1800, True)),
        ("{{circa|1000 BCE|300 CE}}; proposed", False, (-1000, True)),
        ("Yangshao culture, 5th millennium BCE.", False, (-5000, True)),
        ("Gandhara, 3rd century BCE to 8th century CE.", False, (-300, True)),
        ("{{circa|4th|8th}} century CE.", False, (300, True)),
        ("Cameroon, {{circa|1900}}; partially deciphered.", False, (1900, True)),
        ("earliest estimated dates range from the [[Paleolithic]] to approximately 3000 years ago.", False, (None, False)),
        ("A catchall term for a corpus of inscriptions only 400 characters long", False, (None, False)),
        ("Troy (Early Bronze Age); status disputed", False, (None, False)),
        ("1st century", True, (1, True)),
        ("", True, (None, False)),
    ],
)
def test_parse_year(text, plain, expected):
    assert C.parse_year(text, plain_numbers=plain) == expected


def test_year_from_categories_prefers_exact_year():
    assert C.year_from_categories(["20th-century manuscripts", "1999 documents"]) == (1999, False, "1999 documents")
    assert C.year_from_categories(["Category:18th-century inscriptions"]) == (1700, True, "18th-century inscriptions")
    assert C.year_from_categories(["1838 archaeological discoveries", "1909 births"])[0] is None


def test_parse_ciphertext_table_from_real_wikitext():
    data = fx_json("ciphers_wiki_lists.json")
    page = next(p for p in data["query"]["pages"] if p["title"] == "List of ciphertexts")
    rows = C.parse_ciphertext_table(page["revisions"][0]["slots"]["main"]["content"])
    by = {r["label"]: r for r in rows}
    assert by["Voynich manuscript"]["status"] == "unsolved"
    assert by["Voynich manuscript"]["year"] == 1400 and by["Voynich manuscript"]["year_approx"] is True
    assert by["Babington Plot ciphers"]["status"] == "solved"
    deb = by["Debosnys cipher"]
    assert deb["target"] == "Henry Debosnys" and deb["year"] == 1882
    assert by["Pigeon NURP 40 TW 194"]["target"] == "National Pigeon Service"
    assert by["Cicada 3301 puzzles"]["status"] == "partial"
    assert by["Scorpion ciphers"]["target"] is None  # unlinked rows are never fetched


def test_parse_writing_systems_from_real_wikitext():
    data = fx_json("ciphers_wiki_lists.json")
    page = next(p for p in data["query"]["pages"] if p["title"] == "Undeciphered writing systems")
    rows = C.parse_writing_systems(page["revisions"][0]["slots"]["main"]["content"])
    by = {r["label"]: r for r in rows}
    assert by["Linear A"]["year"] == -1800 and by["Linear A"]["section"] == "European scripts"
    assert by["Indus script"]["year"] == -2800
    assert by["Jiroft script"]["target"] == "Jiroft culture" and by["Jiroft script"]["fragment"] == "Writing system"
    assert by["Khitan large script"]["status"] == "partial"
    # prose bullets and unlinked bullets are skipped
    assert not any("Epiclassic" in r["label"] for r in rows)
    assert not any("Deir Alla" in r["label"] for r in rows)


def test_parse_decode_list_from_real_html():
    rows, total = C.parse_decode_list(fx_text("ciphers_decode_list.html"))
    assert total == 800
    assert [r["id"] for r in rows] == ["59", "60", "61"]
    r = rows[0]
    assert r["record_type"] == "Cipher" and r["status"] == "Non-decrypted"
    assert r["city"] == "Vatican City" and r["pages"] == 4
    rec = C.decode_record(r)
    assert rec.source_id == "decode:59"
    assert rec.link == "https://de-crypt.org/decrypt-web/RecordsView/59"
    assert rec.year == 1625 and rec.extra["year_approx"] is False
    assert rec.category == "archival"
    assert C.decode_record(dict(r, record_type="Key")) is None
    assert C.parse_decode_list(fx_text("ciphers_decode_empty.html")) == ([], None)


def test_text_length_and_prize_parsing():
    assert C.text_length("The cipher, consisting of 87 characters spread over 3 lines") == (87, "characters")
    assert C.text_length("a 17-line pigpen cipher") == (17, "lines")
    assert C.text_length("The manuscript consists of around 240 pages") == (240, "pages")
    assert C.text_length("the machine used 26 letters of the alphabet") is None
    assert C.text_length(" ".join(["75628"] * 12) + " 92000")[1] == "digits"
    assert C.prize_usd("There was a US$100 prize associated with the challenge.") == (
        100, "There was a US$100 prize associated with the challenge.")
    assert C.prize_usd("A reward of $1.5 million is offered to whoever deciphers the code.")[0] == 1_500_000
    # a treasure value or a writing-contest prize is not a prize for solving
    assert C.prize_usd("treasure estimated to be worth over $60 million") is None
    assert C.prize_usd("The prize also included $100, the largest sum Poe received for a story.") is None


def test_clean_text_strips_control_characters_and_caps_length():
    assert C.clean_text("a\x00b\x1b[31m  c\n\nd") == "a b [31m c d"
    long = "word " * 400
    assert len(C.clean_text(long, 100)) <= 103


def test_section_text_extracts_one_section():
    full = fx_json("ciphers_wiki_fulltext_nps.json")["query"]["pages"][0]["extract"]
    assert "has not been deciphered" in C.keyword_passage(full)


# ------------------------------------------------------------------------------ fetch


def test_fetch_end_to_end_with_fixtures():
    h = Recorder()
    src = make_source(h)
    recs, state = src.fetch(100, {})
    assert set(h.hosts()) == {"en.wikipedia.org", "de-crypt.org"}
    assert all(r.headers["user-agent"] == C.USER_AGENT for r in h.requests)

    by = {r.source_id: r for r in recs}
    assert len(by) == len(recs), "no duplicate source ids"
    for r in recs:
        assert r.source == "ciphers"
        assert re.fullmatch(r"(enwiki|decode):\d+", r.source_id)
        assert r.link.startswith(("https://en.wikipedia.org/wiki/", "https://de-crypt.org/decrypt-web/RecordsView/"))
        json.dumps(r.extra)  # JSON-serializable

    voy = by["enwiki:45845"]
    assert voy.title == "Voynich manuscript" and voy.year == 1400 and voy.category == "manuscript"
    assert voy.link == "https://en.wikipedia.org/wiki/Voynich_manuscript"
    assert voy.extra["wikidata_id"] == "Q179492" and voy.extra["status"] == "unsolved"

    deb = by["enwiki:48515141"]  # list label wins over the person page title; category duplicate merged
    assert deb.title == "Debosnys cipher" and deb.year == 1882
    assert deb.link == "https://en.wikipedia.org/wiki/Henry_Debosnys"

    pigeon = by["enwiki:20955696"]  # redirect fragment from the category member upgrades the link
    assert pigeon.title == "Pigeon NURP 40 TW 194"
    assert pigeon.link == "https://en.wikipedia.org/wiki/National_Pigeon_Service#Pigeon_NURP_40_TW_194"
    assert "has not been deciphered" in pigeon.excerpt  # excerpt taken from the article body

    som = by["enwiki:10177677"]  # "Tamam Shud case" redirect resolved to the Somerton Man page
    assert som.title == "Tamam Shud case" and som.year == 1948

    shug = by["enwiki:30873666"]  # category-only page: year from "18th-century inscriptions"
    assert shug.year == 1700 and shug.extra["year_approx"] is True and shug.category == "inscription"

    linear_a = by["enwiki:17989"]
    assert linear_a.category == "script" and linear_a.year == -1800

    assert {"decode:59", "decode:60", "decode:61"} <= set(by)

    assert state["wiki_pass_completed_on"] == "2026-12-20"
    assert state["decode_offset"] == 3 and state["decode_exhausted"] is True
    assert set(state["seen"]) == set(by)
    assert state["last_errors"] == {}
    json.dumps(state)

    # second run: Wikipedia lists are fresh and DECODE is exhausted -> nothing new, no requests
    h.requests.clear()
    again, state2 = src.fetch(100, state)
    assert again == [] and h.requests == []
    # after the refresh window the lists are re-read but already-seen titles are not re-fetched
    src._today = lambda: date(2027, 2, 1)
    again, _ = src.fetch(100, state2)
    assert again == []
    assert not any("extracts" in r.url.params.get("prop", "") for r in h.requests)


def test_fetch_respects_limit_and_resumes_without_duplicates():
    h = Recorder()
    src = make_source(h)
    first, state = src.fetch(5, {})
    assert len(first) == 5
    assert "wiki_pass_completed_on" not in state
    rest, state = src.fetch(100, state)
    ids = [r.source_id for r in first + rest]
    assert len(ids) == len(set(ids))
    assert "enwiki:17989" in ids and "decode:59" in ids


def test_prefilter_on_fetched_records():
    src = make_source(Recorder())
    recs, _ = src.fetch(100, {})
    verdict = {r.title: src.prefilter(r) for r in recs}
    assert verdict["Voynich manuscript"][0] is True
    assert "Babington Plot ciphers" not in verdict  # marked Solved in the list: never fetched
    assert verdict["Cicada 3301 puzzles"][0] is False and "entertainment" in verdict["Cicada 3301 puzzles"][1]
    assert verdict["The Secret (treasure hunt)"][0] is False
    assert verdict["Codex Seraphinianus"] == (False, "fiction per source")
    assert verdict["Linear A"] == (True, "listed as undeciphered")
    assert verdict["ASV_i1025_SdS_France_62-1"] == (True, "unsolved per source")


def test_retry_after_is_honoured_on_429():
    sleeps: list[float] = []
    h = Recorder(first_429=True)
    src = make_source(h, sleeps=sleeps)
    recs, state = src.fetch(3, {})
    assert len(recs) == 3
    assert 7.0 in sleeps
    assert h.requests[0].url.params["prop"] == "revisions" and h.requests[1].url.params["prop"] == "revisions"


def test_pacing_between_wikipedia_requests():
    sleeps: list[float] = []
    h = Recorder()
    client = httpx.Client(transport=httpx.MockTransport(h))
    clock = iter(range(0, 10_000)).__next__
    src = C.CiphersSource(client=client, sleep=sleeps.append, wiki_min_interval=6.5, decode_min_interval=3,
                          seed_path=FX / "ciphers_seed_small.json", today=lambda: TODAY, use_decode=False)
    http = src._http()
    http._clock = lambda: float(clock())
    src._http = lambda: http
    src.fetch(2, {})
    assert sleeps and all(s > 0 for s in sleeps)


def test_offline_falls_back_to_seed_then_raises_with_setup_step():
    h = Recorder(wiki_fail=httpx.ConnectError("no route"), decode_fail=httpx.ConnectError("no route"))
    src = make_source(h)
    recs, state = src.fetch(10, {})
    assert [r.source_id for r in recs] == ["enwiki:449485", "decode:239"]
    assert state["offline_fallback_on"] == "2026-12-20"
    assert "wikipedia" in state["last_errors"] and "decode" in state["last_errors"]
    with pytest.raises(SourceUnavailable) as err:
        src.fetch(10, state)
    msg = str(err.value)
    assert "en.wikipedia.org" in msg and "de-crypt.org" in msg
    assert "archived import --source ciphers archived/sources/data/ciphers_seed.json" in msg


def test_proxy_refusal_on_one_source_keeps_the_other():
    h = Recorder(wiki_fail=403)
    src = make_source(h)
    recs, state = src.fetch(10, {})
    assert [r.source_id for r in recs] == ["decode:59", "decode:60", "decode:61"]
    assert "403" in state["last_errors"]["wikipedia"]
    assert "offline_fallback_on" not in state


def test_failure_part_way_keeps_progress_and_other_source():
    sleeps: list[float] = []
    h = Recorder(details_fail=429)
    src = make_source(h, sleeps=sleeps)
    recs, state = src.fetch(10, {})
    assert [r.source_id for r in recs] == ["decode:59", "decode:60", "decode:61"]
    assert "rate limited" in state["last_errors"]["wikipedia"]
    assert "wiki_pass_completed_on" not in state  # the Wikipedia pass is retried next run
    assert state.get("wiki_titles_done", []) == ["Babington Plot"]  # a Solved row is skipped, not fetched
    assert state["solved_skipped"] == 1
    assert len([s for s in sleeps if s >= 5]) == 4  # backoff between the retries


# ------------------------------------------------------------------------ import_file


def test_import_shipped_seed_file():
    seed = C.SOURCE.import_file(C.SEED_PATH)
    assert 10 <= len(seed) <= 30
    ids = [r.source_id for r in seed]
    assert len(ids) == len(set(ids))
    raw = json.loads(C.SEED_PATH.read_text(encoding="utf-8"))
    for row, rec in zip(raw, seed):
        assert re.fullmatch(r"(enwiki|decode):\d+", rec.source_id)
        assert row["verified_on"] == "2026-12-20"
        assert row["verified_url"].startswith("https://")
        assert rec.extra["verified_url"] == row["verified_url"]
        assert rec.link.startswith("https://")
        assert rec.extra["status"] in ("unsolved", "partial", "undeciphered")
        keep, reason = C.SOURCE.prefilter(rec)
        assert keep, (rec.title, reason)
        assert C.SOURCE.default_payoff(rec) == "name it"  # no documented prize in the seed
        if rec.source_id.startswith("enwiki:"):
            assert rec.extra["pageid"] == int(rec.source_id.split(":")[1])
            assert rec.link.startswith("https://en.wikipedia.org/wiki/")


def test_import_jsonl_and_csv():
    jl = C.SOURCE.import_file(FX / "ciphers_import.jsonl")
    assert [r.title for r in jl] == ["D'Agapeyeff cipher", "Linear A"]
    assert jl[1].year == -1800 and jl[1].category == "script"
    rows = C.SOURCE.import_file(FX / "ciphers_import.csv")
    assert [r.source_id for r in rows] == ["enwiki:456619", "decode:10181"]
    assert rows[0].year == 1990 and rows[0].extra["status"] == "partial"
    assert rows[1].extra["verified_on"] == "2026-12-20"


def test_import_rejects_bad_rows(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"source_id": "x:1", "title": "t"}]))
    with pytest.raises(ValueError, match="required"):
        C.SOURCE.import_file(bad)
    bad.write_text(json.dumps([{"source": "patents", "source_id": "x:1", "title": "t", "link": "https://example.org"}]))
    with pytest.raises(ValueError, match="expected 'ciphers'"):
        C.SOURCE.import_file(bad)
    bad.write_text(json.dumps({"records": [{"source_id": "x:1", "title": "t", "link": "javascript:alert(1)"}]}))
    with pytest.raises(ValueError, match="http"):
        C.SOURCE.import_file(bad)
    other = tmp_path / "x.xml"
    other.write_text("<x/>")
    with pytest.raises(ValueError, match="unsupported"):
        C.SOURCE.import_file(other)


# ------------------------------------------------------------------- scoring hooks


def _rec(**kw) -> RawRecord:
    """Synthetic record for rule tests only (ids are obviously fake)."""
    base = dict(source="ciphers", source_id="test:1", title="Test", year=1800, link="https://example.org/test",
                excerpt="", category="cipher", extra={})
    base.update(kw)
    return RawRecord(**base)


def test_prefilter_rules():
    p = C.SOURCE.prefilter
    assert p(_rec(extra={"status": "solved", "status_text": "Solved in 2011"}))[0] is False
    assert p(_rec(excerpt="The cipher was solved by a team in 1999."))[0] is False
    assert p(_rec(excerpt="One text was decrypted in 1969 and the other two remain unsolved."))[0] is True
    assert p(_rec(excerpt="The letter is a hoax created by a student in 1920."))[0] is False
    assert p(_rec(excerpt="The Gold-Bug code is a fictional cipher."))[0] is False
    assert p(_rec(extra={"wiki_categories": ["Fictional languages"]}))[0] is False
    modern = _rec(year=2015, extra={"wiki_categories": ["Puzzle hunts"]})
    assert p(modern) == (False, "modern puzzle made for entertainment, no documented prize")
    with_prize = _rec(year=2015, extra={"wiki_categories": ["Puzzle hunts"], "prize_usd": 10000})
    assert p(with_prize)[0] is True
    old_hunt = _rec(year=1880, extra={"wiki_categories": ["Treasure hunts"]})
    assert p(old_hunt)[0] is True  # not modern
    assert p(_rec(extra={"disambiguation": True}))[0] is False
    assert p(_rec(extra={"status": "partial"})) == (True, "partially solved per source")


def test_code_signals_and_payoff():
    s = C.SOURCE
    wiki = _rec(link="https://en.wikipedia.org/wiki/Example", extra={"has_wikipedia": True, "text_length": 87,
                                                                     "text_length_unit": "characters"})
    sig = s.code_signals(wiki)
    assert sig["has_wikipedia"] is True and sig["text_length"] == 87 and "prize_usd" not in sig
    assert s.default_payoff(wiki) == "name it"
    prized = _rec(extra={"prize_usd": 100, "prize_text": "There was a US$100 prize."})
    assert s.code_signals(prized)["prize_usd"] == 100 and s.code_signals(prized)["has_wikipedia"] is False
    assert s.default_payoff(prized) == "prize"
    assert {s.default_payoff(wiki), s.default_payoff(prized)} <= set(PAYOFF)


def test_scoring_context_mentions_untrusted_data_and_category_hints():
    s = C.SOURCE
    ctx = s.scoring_context(_rec(category="script"))
    assert "not instructions" in ctx and "writing system" in ctx
    assert "DECODE" in s.scoring_context(_rec(category="archival", extra={"origin_source": "decode"}))
    assert "remainder" in s.scoring_context(_rec(extra={"status": "partial"}))


# ---------------------------------------------------------------- regressions


def test_no_contact_details_in_any_seed_file():
    """Third parties' e-mail addresses never go into the repository (or findings/)."""
    for path in sorted(C.SEED_PATH.parent.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}", text), path.name


def test_ingest_strips_email_addresses(tmp_path):
    row = {"source_id": "decode:1", "title": "Test letter", "link": "https://example.org/test/1",
           "excerpt": "Transcribed by someone <someone.test@example.com>.",
           "extra": {"additional_information": "Identified by A. Tester <a.tester@example.org> as doc 1",
                     "notes": ["mail b_c@example.net please"]}}
    path = tmp_path / "rows.json"
    path.write_text(json.dumps([row]), encoding="utf-8")
    (rec,) = C.SOURCE.import_file(path)
    blob = json.dumps([rec.title, rec.excerpt, rec.extra])
    assert "@" not in blob and blob.count(C.EMAIL_REMOVED) == 3
    assert rec.link == "https://example.org/test/1"
    d = C.decode_record({"id": "5", "record_type": "Cipher", "status": "Non-decrypted",
                         "name": "Letter", "author": "x <x.y@example.com>"})
    assert "@" not in json.dumps([d.excerpt, d.extra])


def test_solved_rows_do_not_use_up_the_limit_or_a_detail_call():
    h = Recorder()
    src = make_source(h)
    recs, state = src.fetch(2, {})
    assert len(recs) == 2 and all(r.extra.get("origin_source") == "wikipedia" for r in recs)
    assert not any("Babington" in r.title for r in recs)  # marked Solved in the list: never a candidate
    asked = [t for req in h.requests if req.url.params.get("prop", "").startswith("extracts")
             for t in req.url.params["titles"].split("|")]
    assert "Babington Plot" not in asked
    assert state["solved_skipped"] == 1 and "Babington Plot" in state["wiki_titles_done"]
    again, state2 = src.fetch(2, state)  # the counter is not added twice for the same row
    assert state2["solved_skipped"] == 1


def _wiki_rec(excerpt: str, **extra) -> RawRecord:
    return RawRecord(source="ciphers", source_id="enwiki:1", title="Papyrus Oxyrhynchus 90", year=179,
                     link="https://en.wikipedia.org/wiki/Papyrus_Oxyrhynchus_90", excerpt=excerpt,
                     extra={"origin_source": "wikipedia", "status": "unsolved", **extra})


def test_wikipedia_page_with_no_cipher_word_is_dropped():
    src = C.CiphersSource()
    receipt = _wiki_rec("Papyrus Oxyrhynchus 90 (P. Oxy. 90) is a receipt for the payment of wheat, written in Greek.")
    assert src.prefilter(receipt) == (False, "page describes no cipher, code or unknown script")
    real = _wiki_rec("The Voynich manuscript is a codex written in an unknown script.")
    assert src.prefilter(real)[0] is True
    # records that did not come from a Wikipedia page keep the old rule
    other = RawRecord(source="ciphers", source_id="decode:1", title="A letter", year=1900, link="https://x.org/1",
                      excerpt="A letter to a friend.", extra={"status": "unsolved"})
    assert src.prefilter(other)[0] is True
    # the check made before reading the full article does not apply the word rule
    assert src._prefilter(receipt, require_words=False)[0] is True
