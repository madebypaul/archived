"""Tests for archived.sources.skyplates (Harvard DASCH). Fixtures only, no network."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import httpx
import pytest

from archived.models import PAYOFF, SOURCES, RawRecord
from archived.sources import get_source
from archived.sources.base import SourceUnavailable
from archived.sources import skyplates as sp

FIX = Path(__file__).parent / "fixtures"
QUERYCAT = json.loads((FIX / "skyplates_querycat.json").read_text())
LIGHTCURVE = json.loads((FIX / "skyplates_lightcurve.json").read_text())
HEALTH_OK = {"status": "ready", "message": "DB is available and fully loaded"}


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Any accidental real HTTP call fails loudly; MockTransport is unaffected."""

    def refuse(self, request):
        raise AssertionError(f"real network call attempted in tests: {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.delenv(sp.API_KEY_ENV, raising=False)


def make_source(handler, seed_path: Path | None = None) -> sp.SkyplatesSource:
    src = sp.SkyplatesSource()
    src.request_interval = 0.0
    src.client_factory = lambda headers: httpx.Client(headers=headers, transport=httpx.MockTransport(handler))
    if seed_path is not None:
        src.seed_path = seed_path
    return src


def ok_handler(calls: list, overrides: dict | None = None):
    overrides = overrides or {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        for suffix, response in overrides.items():
            if path.endswith(suffix):
                return response(request) if callable(response) else response
        if path.endswith("/health"):
            return httpx.Response(200, json=HEALTH_OK)
        if path.endswith("/dasch/dr7/querycat"):
            return httpx.Response(200, json=QUERYCAT)
        if path.endswith("/dasch/dr7/lightcurve"):
            return httpx.Response(200, json=LIGHTCURVE)
        return httpx.Response(404, json={"message": "Not Found"})

    return handler


def write_seed(tmp_path: Path, entries: list[dict]) -> Path:
    p = tmp_path / "seed.json"
    p.write_text(json.dumps({"entries": entries}))
    return p


SEED_ENTRIES = sp.load_seed()


# ------------------------------------------------------------------ registry + seed


def test_registered_and_contract():
    src = sp.SOURCE  # the plate half of the astronomy topic
    assert type(get_source("astronomy").plates) is type(src)
    assert src.name == "astronomy" and "astronomy" in SOURCES and "skyplates" not in SOURCES
    assert src.categories == sp.CATEGORIES
    rec = sp.record_from_entry(SEED_ENTRIES[0])
    assert src.default_payoff(rec) == "name it"
    assert src.default_payoff(rec) in PAYOFF


def test_seed_entries_are_verified_and_well_formed():
    ids = [e["source_id"] for e in SEED_ENTRIES]
    assert len(ids) == len(set(ids)) == 15
    for e in SEED_ENTRIES:
        assert e["verified_on"] == "2026-12-20"
        assert e["verified_url"].startswith("https://")
        assert re.match(r"^https://", e["link"])
        assert e["category"] in sp.CATEGORIES
        assert e["source_id"] in e["title"]
        assert e["year"] is None or 1880 <= e["year"] <= 1995
        assert e["excerpt"]
        ra, dec = e.get("ra_deg"), e.get("dec_deg")
        assert (ra is None) == (dec is None)
        if ra is not None:
            assert 0 <= ra < 360 and -90 <= dec <= 90


def test_seed_kic_ids_match_names_on_page():
    for e in SEED_ENTRIES:
        if e["source_id"].startswith("KIC ") and e["name_on_page"].startswith("K"):
            assert e["name_on_page"] in ("K" + e["source_id"][4:], e["source_id"])


# ---------------------------------------------------------------- lightcurve parsing


def test_summarize_lightcurve_counts_and_dip():
    s = sp.summarize_lightcurve(LIGHTCURVE)
    assert s["n_rows"] == 78
    assert s["n_nondetections"] == 3
    assert s["n_rejected"] == 3
    assert s["n_good"] == 72
    assert s["first_year"] == 1891 and s["last_year"] == 1988
    # DASCH J073606.5+211411: "a 1 mag dip from 1930s to 1950s" (Tang 2010)
    assert s["faintest_decade"] == 1930
    assert s["decade_range_mag"] > 1.0
    json.dumps(s)


def test_summarize_lightcurve_accepts_camel_case_header():
    header = next(csv.reader([LIGHTCURVE[0]]))
    camel = [re.sub(r"_([a-z])", lambda m: m.group(1).upper(), h) for h in header]
    out = io_line(camel)
    assert sp.summarize_lightcurve([out] + LIGHTCURVE[1:]) == sp.summarize_lightcurve(LIGHTCURVE)


def io_line(values: list[str]) -> str:
    import io

    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(values)
    return buf.getvalue()


def test_summarize_lightcurve_empty_and_missing_columns():
    assert sp.summarize_lightcurve([])["n_good"] == 0
    assert "error" in sp.summarize_lightcurve(["foo,bar", "1,2"])


def test_nearest_catalog_match_picks_closest():
    m = sp.nearest_catalog_match(QUERYCAT)
    assert m["ref_text"] == "APASS_J184008.2+433434"
    assert m["ref_number"] == 418400821433434 and m["gsc_bin_index"] == 142717962
    assert m["sep_arcsec"] < 0.2 and m["num_matches"] == 4528
    assert sp.nearest_catalog_match(QUERYCAT, radius_arcsec=0.01) is None


# -------------------------------------------------------------------------- fetch


def test_fetch_enriches_seed_and_tracks_state():
    calls: list = []
    src = make_source(ok_handler(calls))
    recs, state = src.fetch(2, {})
    assert [r.source_id for r in recs] == [SEED_ENTRIES[0]["source_id"], SEED_ENTRIES[1]["source_id"]]
    r = recs[0]
    assert r.source == "astronomy" and r.link == SEED_ENTRIES[0]["link"]
    assert r.extra["dasch"]["status"] == "ok"
    assert r.extra["dasch"]["match"]["ref_text"] == "APASS_J184008.2+433434"
    assert r.extra["dasch"]["lightcurve"]["n_good"] == 72
    # no year on the page -> year of the earliest good DASCH plate
    assert r.year == 1891 and r.extra["year_basis"] == "earliest_dasch_plate"
    assert state["emitted"] == [x.source_id for x in recs] and state["exhausted"] is False
    # 1 health + 2 x (querycat + lightcurve)
    assert len(calls) == 5
    assert all(c.headers["user-agent"] == sp.USER_AGENT for c in calls)
    assert all(str(c.url).startswith(sp.PUBLIC_API) for c in calls)
    assert "x-api-key" not in calls[0].headers
    body = json.loads(calls[1].content)
    assert body["refcat"] == "apass" and body["radius_arcsec"] == sp.MATCH_RADIUS_ARCSEC

    recs2, state2 = src.fetch(100, state)
    assert len(recs2) == 13
    assert not {r.source_id for r in recs2} & set(state["emitted"])
    assert state2["exhausted"] is True
    stated = {r.source_id: r for r in recs2}
    assert stated["KIC 4644922"].year == 1890 and stated["KIC 4644922"].extra["year_basis"] == "stated"
    assert stated["KIC 8462852"].extra["dasch"]["status"] == "no_position"

    recs3, state3 = src.fetch(10, state2)
    assert recs3 == [] and state3["exhausted"] is True


def test_fetch_limit_zero_makes_no_calls():
    calls: list = []
    recs, state = make_source(ok_handler(calls)).fetch(0, {})
    assert recs == [] and calls == []


def test_fetch_unreachable_raises_source_unavailable_with_setup_steps():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(SourceUnavailable) as exc:
        make_source(handler).fetch(5, {})
    msg = str(exc.value)
    assert "api.starglass.cfa.harvard.edu" in msg
    assert sp.SEED_IMPORT_HINT in msg
    assert sp.API_KEY_ENV in msg


def test_fetch_health_rate_limited_raises():
    calls: list = []
    handler = ok_handler(calls, {"/health": httpx.Response(429, json={"message": "Too Many Requests"})})
    with pytest.raises(SourceUnavailable, match="429"):
        make_source(handler).fetch(5, {})


def test_fetch_stops_gently_on_429_and_resumes():
    calls: list = []
    state_box = {"n": 0}

    def querycat(request):
        state_box["n"] += 1
        if state_box["n"] == 2:
            return httpx.Response(429, json={"message": "Too Many Requests"})
        return httpx.Response(200, json=QUERYCAT)

    src = make_source(ok_handler(calls, {"/dasch/dr7/querycat": querycat}))
    recs, state = src.fetch(5, {})
    assert len(recs) == 1 and state["emitted"] == [recs[0].source_id]
    assert "rate_limited_on" in state and state["exhausted"] is False
    recs2, state2 = src.fetch(1, state)
    assert recs2[0].source_id == SEED_ENTRIES[1]["source_id"]


def test_fetch_retries_transient_errors_then_emits(tmp_path):
    seed = write_seed(tmp_path, [SEED_ENTRIES[0]])
    calls: list = []
    handler = ok_handler(calls, {"/dasch/dr7/lightcurve": httpx.Response(500, json={"message": "boom"})})
    src = make_source(handler, seed)
    state: dict = {}
    for attempt in range(1, sp.MAX_LOOKUP_ATTEMPTS):
        recs, state = src.fetch(5, state)
        assert recs == [] and state["failures"] == {SEED_ENTRIES[0]["source_id"]: attempt}
    recs, state = src.fetch(5, state)
    assert len(recs) == 1 and recs[0].extra["dasch"]["status"] == "error"
    assert state["failures"] == {} and state["exhausted"] is True


def test_fetch_no_match_is_recorded(tmp_path):
    seed = write_seed(tmp_path, [SEED_ENTRIES[0]])
    calls: list = []
    handler = ok_handler(calls, {"/dasch/dr7/querycat": httpx.Response(200, json=QUERYCAT[:1])})
    recs, _ = make_source(handler, seed).fetch(5, {})
    assert recs[0].extra["dasch"]["status"] == "no_match"
    assert recs[0].year is None and recs[0].extra["year_basis"] is None


def test_fetch_uses_registered_api_with_key(monkeypatch):
    monkeypatch.setenv(sp.API_KEY_ENV, "k" * 40)
    calls: list = []
    make_source(ok_handler(calls)).fetch(1, {})
    assert all(str(c.url).startswith(sp.FULL_API) for c in calls)
    assert calls[0].headers["x-api-key"] == "k" * 40


def test_fetch_bad_key_says_so(monkeypatch):
    monkeypatch.setenv(sp.API_KEY_ENV, "bad")
    handler = ok_handler([], {"/health": httpx.Response(403, json={"message": "Forbidden"})})
    with pytest.raises(SourceUnavailable, match=sp.API_KEY_ENV):
        make_source(handler).fetch(1, {})


# ------------------------------------------------------------------------- import


def test_import_seed_file_matches_seed_and_prefilter():
    recs = sp.SOURCE.import_file(sp.SEED_PATH)
    assert [r.source_id for r in recs] == [e["source_id"] for e in SEED_ENTRIES]
    dropped = {r.source_id: sp.SOURCE.prefilter(r)[1] for r in recs if not sp.SOURCE.prefilter(r)[0]}
    assert list(dropped) == ["KIC 11229003"] and "MIRA" in dropped["KIC 11229003"]
    by_id = {r.source_id: r for r in recs}
    j0754 = by_id["DASCH J075445.9+164141"]
    assert j0754.year == 1930 and j0754.category == "dimming"
    assert j0754.extra["verified_url"].startswith("https://dasch.cfa.harvard.edu/")
    assert j0754.extra["ra_deg"] == pytest.approx(118.69125)


def test_import_csv_normalizes_and_keeps_linkless_rows_for_prefilter():
    recs = sp.SOURCE.import_file(FIX / "skyplates_import.csv")
    assert [r.source_id for r in recs] == ["KIC 7797807", "KIC 11229003", "KIC 7662831"]
    first = recs[0]
    assert first.category == "other" and first.title == "Sky-plate candidate KIC 7797807"  # no category column
    assert first.extra["published"]["delta_b_mag"] == 0.7 and first.extra["published"]["rms_mag"] == 0.18
    assert "asas_id" not in first.extra["published"]
    assert first.extra["ra_deg"] == pytest.approx(280.03397)
    assert sp.SOURCE.prefilter(recs[0]) == (True, "ok")
    assert sp.SOURCE.prefilter(recs[1])[0] is False  # MIRA
    assert sp.SOURCE.prefilter(recs[2]) == (False, "no verifiable source link")


def test_import_vizier_style_tsv_with_sexagesimal():
    recs = sp.SOURCE.import_file(FIX / "skyplates_vizier.tsv")
    assert [r.source_id for r in recs] == ["DASCH J075445.9+164141", "K4644922"]
    a, b = recs
    assert a.extra["ra_deg"] == pytest.approx(118.69125, abs=1e-5)
    assert a.extra["dec_deg"] == pytest.approx(16.694722, abs=1e-5)
    assert b.extra["ra_deg"] == pytest.approx(288.800417, abs=1e-5)
    assert b.extra["dec_deg"] == pytest.approx(39.713889, abs=1e-5)
    assert a.year == 1930 and b.year == 1890
    assert b.category == "dimming"  # "fading" maps to dimming
    assert b.title == "Long-term dimming candidate K4644922"


def test_import_jsonl_dates_and_untrusted_text():
    recs = sp.SOURCE.import_file(FIX / "skyplates_import.jsonl")
    a, b = recs
    assert a.source_id == "KIC 7797807" and a.year == 1890  # from date_jd
    assert b.source_id == "KIC 8462852" and b.year == 1890  # from plate_date
    assert "\x07" not in b.excerpt and "<script>" in b.excerpt  # kept as inert text; UI escapes it


def test_import_parquet(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    path = tmp_path / "c.parquet"
    pq.write_table(
        pa.table({"source_id": ["KIC 4644922"], "year": [1890], "category": ["dimming"],
                  "link": ["https://dasch.cfa.harvard.edu/publications/thesis_bound_20120510.pdf#page=158"]}),
        path,
    )
    (rec,) = sp.SOURCE.import_file(path)
    assert rec.source_id == "KIC 4644922" and rec.year == 1890 and rec.category == "dimming"


def test_import_rejects_unknown_suffix(tmp_path):
    p = tmp_path / "x.xml"
    p.write_text("<a/>")
    with pytest.raises(ValueError):
        sp.SOURCE.import_file(p)


# ------------------------------------------------------- prefilter / signals / context


def _rec(**extra) -> RawRecord:
    return RawRecord(source="astronomy", source_id="KIC 7797807", title="Variable candidate KIC 7797807",
                     year=None, link="https://dasch.cfa.harvard.edu/publications/thesis_bound_20120510.pdf#page=165",
                     category="variable", extra=extra)


def test_prefilter_too_few_points_and_classified_types():
    assert sp.SOURCE.prefilter(_rec(dasch={"lightcurve": {"n_good": 3}}))[0] is False
    assert sp.SOURCE.prefilter(_rec(dasch={"lightcurve": {"n_good": 300}})) == (True, "ok")
    for t in ("RRAB", "DCEP-FU", "EC"):
        assert sp.SOURCE.prefilter(_rec(published={"asas_type": t}))[0] is False
    for t in ("QPER", "APER", "MISC"):
        assert sp.SOURCE.prefilter(_rec(published={"asas_type": t}))[0] is True
    bad = _rec()
    bad.link = "javascript:alert(1)"
    assert sp.SOURCE.prefilter(bad)[0] is False


def test_code_signals_and_scoring_context_from_fetched_record():
    calls: list = []
    (rec,), _ = make_source(ok_handler(calls)).fetch(1, {})
    sig = sp.SOURCE.code_signals(rec)
    json.dumps(sig)
    assert sig["dasch_lookup"] == "ok" and sig["dasch_n_good"] == 72
    assert sig["dasch_faintest_decade"] == 1930 and sig["in_asas"] is False
    assert sig["published_amplitude_mag"] == 0.7 and sig["prize_usd"] == 0
    ctx = sp.SOURCE.scoring_context(rec)
    assert "DASCH" in ctx and "untrusted" in ctx and "dasch_n_good" in ctx
    assert "72" not in ctx  # values stay in code_signals (data); the guidance only names them
    assert "not in the ASAS variable catalog" in ctx


def test_code_signals_without_lookup():
    rec = sp.record_from_entry(SEED_ENTRIES[-1])  # KIC 8462852, no position
    sig = sp.SOURCE.code_signals(rec)
    assert sig["dasch_lookup"] == "not_queried" and sig["has_position"] is False
    assert sig["published_trend_mag_per_century"] == 0.164


def test_parsers():
    assert sp._parse_ra("19:15:12.1") == pytest.approx(288.800417, abs=1e-5)
    assert sp._parse_ra("400") is None and sp._parse_ra("NA") is None
    assert sp._parse_dec("-05 30 00") == pytest.approx(-5.5)
    assert sp._parse_dec("+91") is None
    assert sp.jd_to_year(2451545.0) == 2000.0
    assert sp._category("Nova") == "outburst" and sp._category("weird") == "other" and sp._category("") == ""
