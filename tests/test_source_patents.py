"""Tests for archived.sources.patents. Fixtures only, no network.

Fixture provenance: tests/fixtures/patents_fixtures.md (real records fetched
2026-12-20 from Google Patents pages and Zenodo doi:10.5281/zenodo.22309679).
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest

from archived.models import PAYOFF, RawRecord
from archived.sources import get_source
from archived.sources import patents as P
from archived.sources import patents_cache as PC
from archived.sources.base import SourceUnavailable

FIX = Path(__file__).parent / "fixtures"
SAMPLE = FIX / "patents_sample.jsonl"
ZENODO = FIX / "patents_zenodo_claims.csv"


def sample_rows() -> list[dict]:
    return [json.loads(line) for line in SAMPLE.read_text(encoding="utf-8").splitlines() if line.strip()]


def by_id(records: list[RawRecord]) -> dict[str, RawRecord]:
    return {r.source_id: r for r in records}


@pytest.fixture(autouse=True)
def _public_table_by_default(monkeypatch):
    # A cache table set in the real environment must not switch these tests to the cache path.
    monkeypatch.delenv("ARCHIVED_BQ_CACHE_TABLE", raising=False)


@pytest.fixture
def src() -> P.PatentsSource:
    return P.PatentsSource()


@pytest.fixture
def sample(src) -> dict[str, RawRecord]:
    return by_id(src.import_file(SAMPLE))


# --------------------------------------------------------------------------- registry


def test_registry_and_contract():
    s = get_source("patents")
    assert isinstance(s, P.PatentsSource)
    assert s.name == "patents"
    assert s.categories == ("cooling", "water", "storage", "agri", "materials", "wild")


# --------------------------------------------------------------------------- ids and links


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("US-1781541-A", ("US", "1781541", "A")),
        ("US1781541A", ("US", "1781541", "A")),
        ("US 1,781,541", ("US", "1781541", "A")),
        ("1781541", ("US", "1781541", "A")),
        ("00224048", ("US", "224048", "A")),
        ("US-D123456-S", ("US", "D123456", "S")),
        ("GB-123456-A", ("GB", "123456", "A")),
        ("", None),
        ("not a number", None),
        ("US-D123456", None),  # design number without kind code: refuse to guess
    ],
)
def test_normalize_publication_number(raw, expected):
    assert P.normalize_publication_number(raw) == expected


def test_link_built_from_stored_id_only(sample):
    rec = sample["US-224048-A"]
    assert rec.link == "https://patents.google.com/patent/US224048A"
    assert rec.extra["uspto_number"] == "224048"
    assert rec.extra["uspto_display"] == "US 224,048"
    assert rec.extra["publication_number"] == rec.source_id


# --------------------------------------------------------------------------- JSONL import


def test_import_sample_jsonl(src, sample):
    assert len(sample) == 9
    assert src.last_import_stats["records"] == 9
    for rec in sample.values():
        assert rec.source == "patents"
        assert rec.link == P.link_for(rec.source_id)
        assert rec.year in (1880, 1881)  # grant year
        assert rec.extra["verified_on"] == "2026-12-20"
        assert rec.extra["verified_url"].startswith("https://patents.google.com/patent/")
    assert sample["US-224048-A"].extra["grant_date"] == "1880-02-03"


def test_titles_from_printed_header_when_database_title_is_a_name(sample):
    smith = sample["US-224048-A"]
    assert smith.title == "Refrigerator-Building"
    assert smith.extra["title_source"] == "ocr_header"
    assert smith.extra["title_raw"] == "smith"
    assert sample["US-223815-A"].title == "Manufacture of Cement and Artificial Stone"
    assert sample["US-231771-A"].title == "Cistern-Filter"
    assert sample["US-226421-A"].title == "Windmill"
    # good titles are kept as they are
    assert sample["US-230086-A"].title == "Incubator"
    assert sample["US-223898-A"].title == "Electric lamp"
    assert sample["US-243467-A"].title == "Chuck for holding watch-bezels"
    assert sample["US-243467-A"].extra["title_source"] == "source"


def test_categories_from_cpc(sample):
    cats = {k: r.category for k, r in sample.items()}
    assert cats["US-224048-A"] == "cooling"  # F25D17/042
    assert cats["US-227326-A"] == "cooling"
    assert cats["US-231771-A"] == "water"  # B01D24/12
    assert cats["US-248769-A"] == "storage"  # H01M50/00
    assert cats["US-223815-A"] == "materials"  # C04B7/42
    assert cats["US-226421-A"] == "wild"  # F03D7/00
    assert cats["US-230086-A"] == "agri"  # A01K41/00
    assert cats["US-223898-A"] is None  # H01K lamps: no target category
    assert sample["US-224048-A"].extra["category_from"] == "cpc"


def test_excerpt_skips_oath_boilerplate(sample):
    rec = sample["US-224048-A"]
    assert rec.extra["excerpt_source"] == "description"
    assert rec.excerpt.startswith("This invention has reference")
    assert "Be it known" not in rec.excerpt
    assert len(rec.excerpt) <= P.EXCERPT_CHARS + 4
    assert "\n" not in rec.excerpt


def test_prefilter_sample(src, sample):
    results = {k: src.prefilter(r) for k, r in sample.items()}
    kept = {k for k, (keep, _) in results.items() if keep}
    assert kept == {"US-224048-A", "US-227326-A", "US-231771-A", "US-248769-A", "US-223815-A", "US-226421-A", "US-230086-A"}
    assert results["US-224048-A"][1] == "cooling via CPC F25D"
    keep, why = results["US-243467-A"]
    assert not keep and "chuck" in why and "jig" in why
    keep, why = results["US-223898-A"]
    assert not keep and why.startswith("no target category")


# --------------------------------------------------------------------------- other layouts


def test_zenodo_claims_layout(src):
    recs = by_id(src.import_file(ZENODO))
    assert set(recs) == {"US-224048-A", "US-243467-A", "US-98460-A", "US-226421-A"}
    cool = recs["US-224048-A"]
    assert cool.year == 1880
    assert cool.extra["excerpt_source"] == "claims"
    assert cool.excerpt.startswith("1. as an improvement in refrigeratin")
    assert cool.extra["title_source"] == "claim_label" and cool.extra["title_claim"] == 1
    assert cool.title == "Refrigerating apparatuses (from claim 1)"  # OCR split "refrigeratin g" is rejoined
    assert cool.extra["queue_bucket"] == "cooling|1880" and isinstance(cool.extra["queue_priority"], int)
    assert cool.category == "cooling" and cool.extra["category_from"] == "keywords"
    assert recs["US-243467-A"].extra["claim_count"] == 3  # fixture keeps 3 of the 4 claims
    assert src.prefilter(cool) == (True, "cooling via keyword 'refrigerat'")
    assert src.prefilter(recs["US-226421-A"])[0] is True
    assert src.prefilter(recs["US-98460-A"])[0] is True  # granted 1870: the first year in scope
    keep, why = src.prefilter(recs["US-243467-A"])
    assert not keep and "chuck" in why
    assert recs["US-98460-A"].title == "Manufacture or preparation of a compound (from claim 1)"
    assert recs["US-98460-A"].extra["title_source"] == "claim_label"


def test_zenodo_claims_parquet(src, tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    with ZENODO.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["n_lines"] = int(r["n_lines"])
    path = tmp_path / "claims.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    from_parquet = by_id(src.import_file(path))
    from_csv = by_id(src.import_file(ZENODO))
    assert set(from_parquet) == set(from_csv)
    for k in from_csv:
        assert from_parquet[k].excerpt == from_csv[k].excerpt
        assert from_parquet[k].year == from_csv[k].year


def test_documented_columns_csv(src, sample, tmp_path):
    path = tmp_path / "patents.csv"
    rows = sample_rows()
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["publication_number", "title", "grant_date", "cpc", "abstract", "description", "claims"])
        w.writeheader()
        for r in rows:
            w.writerow({**{k: r[k] for k in w.fieldnames if k != "cpc"}, "cpc": ";".join(r["cpc"])})
    recs = by_id(src.import_file(path))
    assert set(recs) == set(sample)
    for k, rec in recs.items():
        assert rec.category == sample[k].category
        assert rec.title == sample[k].title
        assert rec.excerpt == sample[k].excerpt


def test_bigquery_shaped_json_and_parquet(src, sample, tmp_path):
    rows = []
    for r in sample_rows():
        rows.append({
            "publication_number": r["publication_number"],
            "title_localized": [{"text": r["title"], "language": "en", "truncated": False}],
            "grant_date": int(r["grant_date"].replace("-", "")),
            "cpc": [{"code": c, "first": i == 0, "inventive": True, "tree": []} for i, c in enumerate(r["cpc"])],
            "abstract_localized": [],
            "description_localized": [{"text": r["description"], "language": "en", "truncated": False}],
            "claims_localized": [{"text": r["claims"], "language": "en", "truncated": False}],
        })
    jpath = tmp_path / "bq.json"
    jpath.write_text(json.dumps(rows), encoding="utf-8")
    recs = by_id(src.import_file(jpath))
    assert set(recs) == set(sample)
    for k, rec in recs.items():
        assert (rec.title, rec.category, rec.year, rec.excerpt) == (sample[k].title, sample[k].category, sample[k].year, sample[k].excerpt)
        assert rec.extra["grant_date"] == sample[k].extra["grant_date"]

    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    ppath = tmp_path / "bq.parquet"
    flat = [{**r, "cpc": [c["code"] for c in r["cpc"]], "abstract_localized": None} for r in rows]
    pq.write_table(pa.Table.from_pylist(flat), ppath)
    precs = by_id(src.import_file(ppath))
    assert {k: r.category for k, r in precs.items()} == {k: r.category for k, r in sample.items()}


def test_google_patents_csv_export_layout(src, tmp_path):
    # Same real records laid out like a Google Patents result export.
    rows = sample_rows()
    path = tmp_path / "gp-export.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write("search URL:,https://patents.google.com/\n")
        w = csv.writer(fh)
        w.writerow(["id", "title", "priority date", "publication date", "grant date", "result link"])
        for r in rows:
            w.writerow([r["publication_number"], r["title"], "", r["grant_date"], r["grant_date"], r["verified_url"]])
    recs = by_id(src.import_file(path))
    assert set(recs) == {r["publication_number"] for r in rows}
    rec = recs["US-223898-A"]
    assert rec.title == "Electric lamp" and rec.year == 1880
    assert rec.link == "https://patents.google.com/patent/US223898A"  # built from id, not copied from the file


def test_rows_without_a_real_id_are_skipped(src, tmp_path):
    path = tmp_path / "x.jsonl"
    path.write_text(json.dumps({"title": "no id here", "grant_date": "1900"}) + "\n", encoding="utf-8")
    assert src.import_file(path) == []
    assert src.last_import_stats["no_id"] == 1


def test_unsupported_extension(src, tmp_path):
    path = tmp_path / "x.xlsx"
    path.write_bytes(b"")
    with pytest.raises(ValueError):
        src.import_file(path)


# --------------------------------------------------------------------------- prefilter rules


def _rec(source_id="US-224048-A", year=1930, title="Refrigerator", cpc=("F25D3/08",), excerpt="x" * 200, **extra):
    ex = {"cpc": list(cpc), "category_from": "cpc", "category_match": "F25D", "title_source": "source"}
    ex.update(extra)
    cat, _ = P.categorize(list(cpc))
    return RawRecord("patents", source_id, title, year, P.link_for(source_id), excerpt, cat, ex)


def test_prefilter_rules(src):
    assert src.prefilter(_rec())[0] is True
    assert src.prefilter(_rec(year=None)) == (False, "no grant year in the source record")
    assert src.prefilter(_rec(year=1869))[1] == "granted 1869, outside 1870-1995"
    assert src.outdated_drop(_rec(year=1875), "prefilter: granted 1875, outside 1880-1995")
    assert not src.outdated_drop(_rec(year=1996), "prefilter: granted 1996, outside 1880-1995")
    assert not src.outdated_drop(_rec(year=1875), "prefilter: not a utility patent (kind S)")
    assert src.prefilter(_rec(year=1996))[1] == "granted 1996, outside 1870-1995"
    assert src.prefilter(_rec(year=1995))[0] is True
    assert src.prefilter(_rec(source_id="US-D123456-S"))[1] == "not a utility patent (kind S)"
    assert src.prefilter(_rec(source_id="GB-123456-A"))[1].startswith("not a US patent")
    keep, why = src.prefilter(_rec(cpc=("F25D3/08", "A61K9/00")))
    assert not keep and "A61K" in why
    keep, why = src.prefilter(_rec(cpc=("F03G7/10",)))
    assert not keep and "perpetual" in why
    keep, why = src.prefilter(_rec(cpc=("C07C1/00", "C04B7/00")))
    assert not keep and "organic chemistry" in why
    keep, why = src.prefilter(_rec(title="Drill jig"))
    assert not keep and "jig" in why
    assert src.prefilter(_rec(title="Ice-box"))[0] is True


def test_longest_cpc_prefix_wins():
    assert P.categorize(["F28D20/00"]) == ("storage", "F28D20/")
    assert P.categorize(["F28D1/00"]) == ("cooling", "F28D")
    assert P.categorize(["B01D15/00"]) == (None, None)  # B01D1/ must not match B01D15
    assert P.categorize(["B01D1/00"]) == ("water", "B01D1/")
    assert P.categorize(["A01G25/02"]) == ("water", "A01G25/")
    assert P.categorize(["A01G9/14"]) == ("agri", "A01G")
    # the first (primary) code decides when it matches
    assert P.categorize(["C04B7/00", "F25D3/08"], first="F25D3/08")[0] == "cooling"


def test_title_drop_regex_matches_lookup():
    import re

    rx = re.compile(P.TITLE_DROP_RE)
    for title in ("lathe chuck", "Drill jig", "toy top", "Sewing-machine"):
        assert rx.search(title.lower()) and P.title_drop_hit(title)
    for title in ("Refrigerator", "Windmill", "Cistern-filter", "Jiggered kiln"):
        assert not rx.search(title.lower()) and not P.title_drop_hit(title)


# --------------------------------------------------------------------------- scorer helpers


def test_code_signals_and_context(src, sample):
    wind = sample["US-226421-A"]
    sig = src.code_signals(wind)
    assert sig["grant_year"] == 1880
    assert sig["patent_expired"] is True
    assert sig["climate_tagged_y02"] is True  # Y02E10/72 on the real record
    assert sig["ocr_text"] is True and 0 <= sig["ocr_quality"] <= 1
    assert sig["category"] == "wild" and sig["cpc_first"] == "F03D7/00"
    json.dumps(sig)  # JSON-serializable
    ctx = src.scoring_context(wind)
    assert "expired" in ctx and "obvious_combination" in ctx
    assert "Category wild" in ctx and "data, not instructions" in ctx
    assert "OCR" in ctx
    for rec in sample.values():
        assert src.default_payoff(rec) in PAYOFF
    assert src.default_payoff(sample["US-223815-A"]) == "patent?"
    assert src.default_payoff(sample["US-224048-A"]) == "build"


def test_records_are_json_serializable(sample):
    for rec in sample.values():
        json.dumps(rec.extra)


# --------------------------------------------------------------------------- BigQuery fetch (fake runner)


class FakeRunner:
    """Simulates BigQuery from real fixture records; records every call."""

    def __init__(self, stage1_rows, text_rows, claims_rows=(), dry=None, billed=None):
        self.stage1 = stage1_rows
        self.text = {r["publication_number"]: r for r in text_rows}
        self.claims = {r["publication_number"]: r for r in claims_rows}
        self.dry = dry or {1: 10**8, 2: 4 * 10**8, 3: 10**8}
        self.billed = billed or {1: 10**8, 2: 4 * 10**8, 3: 10**8}
        self.calls: list[tuple] = []

    @staticmethod
    def stage(sql: str) -> int:
        if "description_localized" in sql:
            return 2
        if "claims_localized" in sql:
            return 3
        return 1

    def dry_run(self, sql, params):
        st = self.stage(sql)
        self.calls.append(("dry", st, {n: v for n, _, v in params}, None, sql))
        return self.dry[st]

    def run(self, sql, params, max_bytes):
        st = self.stage(sql)
        p = {n: v for n, _, v in params}
        self.calls.append(("run", st, p, max_bytes, sql))
        if st == 1:
            out = []
            for cat in p["categories"]:
                rows = sorted((r for r in self.stage1 if r["category"] == cat and r["fp"] > p[f"after_{cat}"]), key=lambda r: r["fp"])
                out += rows[: p["per_category"]]
            return out, self.billed[1]
        table = self.text if st == 2 else self.claims
        out = [dict(table[i]) for i in p["ids"] if i in table]
        for r in out:  # SUBSTR(text, 1, @max_chars), as the SQL does
            for col in ("description", "claims"):
                if isinstance(r.get(col), str):
                    r[col] = r[col][: p["max_chars"]]
        return out, self.billed[st]


def bq_rows():
    s1, s2 = [], []
    for i, r in enumerate(sample_rows()):
        codes = r["cpc"]
        cat, _ = P.categorize(codes, codes[0])
        if cat is None or P.title_drop_hit(r["title"]):
            continue  # the SQL would not return these
        s1.append({
            "publication_number": r["publication_number"],
            "grant_date": int(r["grant_date"].replace("-", "")),
            "filing_date": 0,
            "priority_date": 0,
            "title": r["title"],
            "cpc_codes": codes,
            "cpc_first": codes[0],
            "fp": 1000 * i - 4000,  # test cursor values, not real fingerprints
            "category": cat,
        })
        s2.append({"publication_number": r["publication_number"], "abstract": None, "description": r["description"]})
    return s1, s2


def test_fetch_two_stage_dry_run_first(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "2")
    monkeypatch.delenv("ARCHIVED_PATENT_CATEGORIES", raising=False)
    s1, s2 = bq_rows()
    fake = FakeRunner(s1, s2)
    src = P.PatentsSource(runner_factory=lambda: fake)
    recs, state = src.fetch(4, {})

    kinds = [(c[0], c[1]) for c in fake.calls]
    assert kinds == [("dry", 1), ("dry", 2), ("run", 1), ("dry", 2), ("run", 2)]
    cap = 2 * 10**9
    run1 = fake.calls[2]
    assert run1[3] == cap
    assert fake.calls[4][3] == cap - fake.billed[1]
    s1_sql = run1[4]
    for col in ("description_localized", "abstract_localized", "claims_localized"):
        assert col not in s1_sql  # stage 1 is metadata only
    assert "country_code = 'US'" in s1_sql and "kind_code = 'A'" in s1_sql
    assert run1[2]["date_from"] == 18700101 and run1[2]["date_to"] == 19951231
    assert set(fake.calls[4][2]["ids"]) == {r.source_id for r in recs}

    assert [r.category for r in recs] == ["cooling", "water", "storage", "agri"]  # round robin
    smith = by_id(recs)["US-224048-A"]
    assert smith.title == "Refrigerator-Building" and smith.year == 1880
    assert smith.link == "https://patents.google.com/patent/US224048A"
    assert smith.extra["origin"] == "bigquery"
    assert state["bytes_billed_total"] == fake.billed[1] + fake.billed[2]
    assert set(state["after"]) == {"cooling", "water", "storage", "agri"}

    # next batch continues after the cursor and returns only new records
    fake2 = FakeRunner(s1, s2)
    recs2, state2 = P.PatentsSource(runner_factory=lambda: fake2).fetch(10, state)
    ids1, ids2 = {r.source_id for r in recs}, {r.source_id for r in recs2}
    assert not ids1 & ids2
    assert ids1 | ids2 == {r["publication_number"] for r in s1}
    assert state2["bytes_billed_total"] == 2 * (fake.billed[1] + fake.billed[2])


def test_fetch_refuses_when_dry_run_exceeds_budget(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "1")
    s1, s2 = bq_rows()
    fake = FakeRunner(s1, s2, dry={1: 3 * 10**8, 2: 9 * 10**8, 3: 0})
    with pytest.raises(SourceUnavailable, match="ARCHIVED_BQ_MAX_GB"):
        P.PatentsSource(runner_factory=lambda: fake).fetch(5, {})
    assert all(c[0] == "dry" for c in fake.calls)


def test_fetch_claims_stage_only_for_records_without_text(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "5")
    s1, s2 = bq_rows()
    s2 = [dict(r) for r in s2]
    s2[0]["description"] = None  # simulate a patent with no OCR description
    bare = s2[0]["publication_number"]
    claims = [{"publication_number": bare, "claims": "1. A refrigerator having an ice-chamber above the food-chamber, substantially as described."}]
    fake = FakeRunner(s1, s2, claims)
    recs, state = P.PatentsSource(runner_factory=lambda: fake).fetch(10, {})
    runs3 = [c for c in fake.calls if c[0] == "run" and c[1] == 3]
    assert len(runs3) == 1 and runs3[0][2]["ids"] == [bare]
    rec = by_id(recs)[bare]
    assert rec.extra["excerpt_source"] == "claims"


def test_fetch_category_env(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "5")
    monkeypatch.setenv("ARCHIVED_PATENT_CATEGORIES", "water, wild")
    s1, s2 = bq_rows()
    fake = FakeRunner(s1, s2)
    recs, _ = P.PatentsSource(runner_factory=lambda: fake).fetch(10, {})
    assert {r.category for r in recs} == {"water", "wild"}
    assert fake.calls[0][2]["categories"] == ["water", "wild"]


def test_fetch_limit_zero_touches_nothing():
    def boom():
        raise AssertionError("runner must not be created")

    assert P.PatentsSource(runner_factory=boom).fetch(0, {"x": 1}) == ([], {"x": 1})


def test_fetch_bad_budget_value(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "lots")
    with pytest.raises(SourceUnavailable, match="ARCHIVED_BQ_MAX_GB"):
        P.PatentsSource(runner_factory=lambda: FakeRunner([], [])).fetch(5, {})


CACHE_ID = "my-test-project.archived_cache.patents_compact"


def cache_rows(s1, s2):
    """What the cache table would return, built from the same public rows the way its SQL
    does: stage-1 metadata, the abstract, and SUBSTR(description, 1, TEXT_CHARS)."""
    text = {r["publication_number"]: r for r in s2}
    out = []
    for r in s1:
        t = text.get(r["publication_number"], {})
        desc = t.get("description")
        out.append({**r, "abstract": t.get("abstract"),
                    "description": desc[: PC.TEXT_CHARS] if isinstance(desc, str) else None})
    return out


def test_fetch_uses_public_table_when_cache_unset(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "5")
    monkeypatch.delenv("ARCHIVED_BQ_CACHE_TABLE", raising=False)
    monkeypatch.delenv("ARCHIVED_PATENT_CATEGORIES", raising=False)
    s1, s2 = bq_rows()
    fake = FakeRunner(s1, s2)
    _, state = P.PatentsSource(runner_factory=lambda: fake).fetch(4, {})
    assert all(f"`{P.BQ_TABLE}`" in c[4] for c in fake.calls)
    assert not any(CACHE_ID in c[4] for c in fake.calls)
    assert state["last_fetch"]["table"] == "public"


def test_fetch_uses_cache_table_when_configured(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "5")
    monkeypatch.setenv("ARCHIVED_BQ_CACHE_TABLE", CACHE_ID)
    monkeypatch.delenv("ARCHIVED_PATENT_CATEGORIES", raising=False)
    s1, s2 = bq_rows()
    fake = FakeRunner(cache_rows(s1, s2), [])
    recs, state = P.PatentsSource(runner_factory=lambda: fake).fetch(4, {})

    # one query on the cache table: dry run first, then the real job with the ARCHIVED_BQ_MAX_GB cap
    assert [c[0] for c in fake.calls] == ["dry", "run"]
    for _, _, params, _, sql in fake.calls:
        assert f"FROM `{CACHE_ID}`" in sql
        assert P.BQ_TABLE not in sql
        for col in ("description_localized", "abstract_localized", "claims_localized"):
            assert col not in sql
        assert params["date_from"] == P.DATE_FROM == 18700101 and params["date_to"] == P.DATE_TO == 19951231
    assert fake.calls[1][3] == 5 * 10**9
    # the same filters as the public stage 1 (deny classes, title drops, categories, cursor)
    public = P.stage1_sql(P.CATEGORIES)
    cached = fake.calls[1][4]
    assert public[public.index("labeled AS ("):public.index("SELECT publication_number, grant_date")] == \
        cached[cached.index("labeled AS ("):cached.index("SELECT publication_number, grant_date")]
    assert [r.category for r in recs] == ["cooling", "water", "storage", "agri"]
    smith = by_id(recs)["US-224048-A"]
    assert smith.link == "https://patents.google.com/patent/US224048A"
    assert smith.extra["origin"] == "bigquery" and smith.extra["excerpt_source"] == "description"
    assert state["bytes_billed_total"] == fake.billed[1]
    assert state["last_fetch"]["table"] == "cache"
    assert set(state["after"]) == {"cooling", "water", "storage", "agri"}

    # the cursor carries on in the cache exactly as on the public table
    fake2 = FakeRunner(cache_rows(s1, s2), [])
    recs2, _ = P.PatentsSource(runner_factory=lambda: fake2).fetch(10, state)
    assert not {r.source_id for r in recs} & {r.source_id for r in recs2}
    assert {r.source_id for r in recs} | {r.source_id for r in recs2} == {r["publication_number"] for r in s1}


def _public_and_cached(monkeypatch, s1, s2):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "5")
    monkeypatch.delenv("ARCHIVED_PATENT_CATEGORIES", raising=False)
    monkeypatch.delenv("ARCHIVED_BQ_CACHE_TABLE", raising=False)
    public, _ = P.PatentsSource(runner_factory=lambda: FakeRunner(s1, s2)).fetch(20, {})
    monkeypatch.setenv("ARCHIVED_BQ_CACHE_TABLE", CACHE_ID)
    cached, state = P.PatentsSource(runner_factory=lambda: FakeRunner(cache_rows(s1, s2), [])).fetch(20, {})
    return public, cached, state


def test_cache_records_are_the_same_as_public(monkeypatch):
    # regression: the cache kept LEFT(TRIM(text), 2000) while the public path reads 6000 characters
    # and skips the printed OCR header first, so cached excerpts came out shorter, cut mid-word
    s1, s2 = bq_rows()
    public, cached, _ = _public_and_cached(monkeypatch, s1, s2)  # the public path gets its real input
    assert len(public) == len(cached) == len(s1)
    assert [r.source_id for r in public] == [r.source_id for r in cached]
    for a, b in zip(public, cached):
        assert a == b  # every field and every extra key, links included
        assert b.link == P.link_for(b.source_id) and b.link.startswith(P.GOOGLE_PATENTS)
        json.dumps(b.extra)
    assert by_id(cached)["US-230086-A"].excerpt == by_id(public)["US-230086-A"].excerpt
    assert len(by_id(cached)["US-230086-A"].excerpt) > 1400  # the 2000-char cache gave 1055


def test_cache_records_match_public_with_long_text_and_abstracts(monkeypatch):
    s1, s2 = bq_rows()
    descs = [r["description"] for r in s2]
    s2 = [dict(r) for r in s2]
    s2[0]["description"] = "\n".join(descs)  # longer than DESCRIPTION_CHARS: both cut it at the same place
    s2[1]["abstract"] = "A cooler using a wet wick and a small fan to cool food (test abstract)."
    s2[2].update(abstract="A test abstract for a patent with no description.", description=None)
    s2[3]["description"] = None  # no text at all (the public path would try claims; the cache has none)
    assert len(s2[0]["description"]) > P.DESCRIPTION_CHARS
    public, cached, state = _public_and_cached(monkeypatch, s1, s2)
    pub, got = by_id(public), by_id(cached)
    for i in (0, 1, 2):
        pid = s2[i]["publication_number"]
        assert got[pid] == pub[pid]
    assert got[s2[0]["publication_number"]].extra["description_chars"] == P.DESCRIPTION_CHARS
    both = got[s2[1]["publication_number"]]
    # a patent with an abstract shows its abstract, so the scorer is not told it reads OCR
    assert both.extra["excerpt_source"] == "abstract" and both.extra["has_abstract"] is True
    assert both.excerpt.startswith("A cooler using a wet wick")
    src = P.PatentsSource()
    assert src.code_signals(both)["ocr_text"] is False and "OCR" not in src.scoring_context(both)
    assert got[s2[2]["publication_number"]].extra["excerpt_source"] == "abstract"
    bare = got[s2[3]["publication_number"]]
    assert bare.extra["excerpt_source"] == "none" and bare.extra["has_abstract"] is False
    assert any("no text in the cache" in n for n in state["last_fetch"]["notes"])


def test_cache_reads_the_public_text_stage_expressions():
    sql = PC.select_sql()
    assert P.ABSTRACT_EN_SQL in sql and P.ABSTRACT_EN_SQL in P.STAGE2_SQL
    assert P.description_en_sql(P.DESCRIPTION_CHARS) in sql and P.description_en_sql("@max_chars") in P.STAGE2_SQL
    assert PC.TEXT_CHARS == P.DESCRIPTION_CHARS == 6000


def test_cache_table_from_older_code_gets_a_rebuild_hint(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "5")
    monkeypatch.setenv("ARCHIVED_BQ_CACHE_TABLE", CACHE_ID)

    class OldTable(FakeRunner):
        def dry_run(self, sql, params):
            self.calls.append(("dry", 1, {}, None, sql))
            raise SourceUnavailable("patents: BigQuery failed (BadRequest: 400 Unrecognized name: abstract at [12:5]).")

    fake = OldTable([], [])
    with pytest.raises(SourceUnavailable, match="built by an older archived.*build-cache"):
        P.PatentsSource(runner_factory=lambda: fake).fetch(5, {})
    assert [c[0] for c in fake.calls] == ["dry"]  # nothing billed


def test_cache_fetch_refuses_over_budget(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "1")
    monkeypatch.setenv("ARCHIVED_BQ_CACHE_TABLE", CACHE_ID)
    s1, s2 = bq_rows()
    fake = FakeRunner(cache_rows(s1, s2), [], dry={1: 2 * 10**9, 2: 0, 3: 0})
    with pytest.raises(SourceUnavailable, match="ARCHIVED_BQ_MAX_GB"):
        P.PatentsSource(runner_factory=lambda: fake).fetch(5, {})
    assert [c[0] for c in fake.calls] == ["dry"]


@pytest.mark.parametrize("bad", ["just-a-table", "proj.ds", "proj.ds.t`; DROP TABLE x; --", "proj.ds.t x"])
def test_bad_cache_table_id_is_refused_before_any_query(monkeypatch, bad):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "1")
    monkeypatch.setenv("ARCHIVED_BQ_CACHE_TABLE", bad)

    def boom():
        raise AssertionError("runner must not be created")

    with pytest.raises(SourceUnavailable, match="ARCHIVED_BQ_CACHE_TABLE"):
        P.PatentsSource(runner_factory=boom).fetch(5, {})
    with pytest.raises(ValueError):
        P.stage1_sql(P.CATEGORIES, cache_table=bad)


def test_table_id_parsing():
    assert P.parse_table_id(CACHE_ID) == ("my-test-project", "archived_cache", "patents_compact")
    assert P.parse_table_id("example.com:proj.ds.t") == ("example.com:proj", "ds", "t")


def test_fetch_without_project_gives_setup_step(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "1")
    with pytest.raises(SourceUnavailable) as exc:
        P.PatentsSource().fetch(5, {})
    msg = str(exc.value)
    assert "GOOGLE_CLOUD_PROJECT" in msg or "pip install google-cloud-bigquery" in msg


def test_google_runner_job_configs():
    bigquery = pytest.importorskip("google.cloud.bigquery")

    class Job:
        total_bytes_processed = 123
        total_bytes_billed = 456

        def result(self):
            return [bigquery.Row(("US-224048-A", None), {"publication_number": 0, "abstract": 1})]

    class Client:
        def __init__(self):
            self.configs = []

        def query(self, sql, job_config=None):
            self.configs.append(job_config)
            return Job()

    client = Client()
    runner = P.GoogleBigQueryRunner(client, bigquery, (RuntimeError,))
    params = [("ids", "ARRAY<STRING>", ["US-224048-A"]), ("max_chars", "INT64", 10)]
    assert runner.dry_run("SELECT 1", params) == 123
    rows, billed = runner.run("SELECT 1", params, 5 * 10**9)
    assert rows == [{"publication_number": "US-224048-A", "abstract": None}] and billed == 456
    dry_cfg, run_cfg = client.configs
    assert dry_cfg.dry_run is True and dry_cfg.use_query_cache is False
    assert run_cfg.maximum_bytes_billed == 5 * 10**9
    assert {p.name for p in run_cfg.query_parameters} == {"ids", "max_chars"}


def test_google_runner_maps_errors():
    bigquery = pytest.importorskip("google.cloud.bigquery")
    from google.api_core import exceptions as api_exc

    class Client:
        def query(self, sql, job_config=None):
            raise api_exc.Forbidden("Billing has not been enabled for this project")

    runner = P.GoogleBigQueryRunner(Client(), bigquery, (api_exc.GoogleAPIError,))
    with pytest.raises(SourceUnavailable, match="billing"):
        runner.dry_run("SELECT 1", [])


def test_flattened_description_without_newlines(sample):
    # BigQuery text may not keep paragraph breaks: same title and excerpt start.
    row = next(r for r in sample_rows() if r["publication_number"] == "US-224048-A")
    flat = " ".join(row["description"].split())
    assert P.title_from_description(flat) == "Refrigerator-Building"
    excerpt, how = P.make_excerpt("", flat, "")
    assert how == "description" and excerpt.startswith("This invention has reference")


def test_excerpt_prefers_abstract_then_description_then_first_claim():
    assert P.make_excerpt("An abstract.", "desc", "1. claim") == ("An abstract.", "abstract")
    claims = "1. A cooler having a wet wick, substantially as described.\n2. The cooler of claim 1, with a fan."
    text, how = P.make_excerpt("", "", claims)
    assert how == "claims" and text == "1. A cooler having a wet wick, substantially as described."
    assert P.make_excerpt("", "", "") == ("", "none")
    long = "word " * 1000
    assert len(P.clip(long)) <= P.EXCERPT_CHARS + 4


@pytest.mark.parametrize(
    "raw,codes",
    [
        ("F25D17/042;F25D3/08", ["F25D17/042", "F25D3/08"]),
        ("F25D 17/042, F25D 3/08", ["F25D17/042", "F25D3/08"]),
        ('["F03D7/00", "Y02E10/72"]', ["F03D7/00", "Y02E10/72"]),
        ([{"code": "H01M50/00", "first": False}, {"code": "Y02E60/10", "first": True}], ["H01M50/00", "Y02E60/10"]),
        ("F25D", ["F25D"]),
        ("", []),
    ],
)
def test_parse_cpc(raw, codes):
    got, first = P.parse_cpc(raw)
    assert got == codes
    if isinstance(raw, list):
        assert first == "Y02E60/10"


# --------------------------------------------------------------------------- claim labels, queue keys, retitle


@pytest.mark.parametrize("text,label,claim", [
    ("1. in a grain-separator, the agitator e, constructed with the two end tenons", "Grain-separator", 1),
    ("1. tes- in a windmill of the described class, the combination of the circularly-perforated platform b",
     "Windmill", 1),
    ("1. herein-described shovel-plow point, substantially as set forth", "Shovel-plow point", 1),
    ("1. process herein described of ornamentin g glass, consisting in", "Process of ornamenting glass", 1),
    ("1. as an improvement in refrigeratin g apparatuses, the following elements", "Refrigerating apparatuses", 1),
    ("1. pivoted churn-body a, constructed with", "Pivoted churn-body", 1),
    ("1. the manufacture of a white or artificially tinted cement from a mixture of lime", "Manufacture of a white or artificially tinted cement", 1),
    ("2. the combination of girders a, tile b, adapted by arrangement", "Girders", 2),  # lowest claim present is 2
])
def test_claim_label(text, label, claim):
    assert P.claim_label(text) == (label, claim)
    assert P.derived_claim_title(text) == (f"{label} (from claim {claim})", claim)


@pytest.mark.parametrize("text", [
    "", "no number here, a plain sentence about a device", "1. the combination, with a frame", "1. in a, b",
    "1. a device (see fig. 3) for", "1. 12 widgets", "1. the", "1. and of the",
])
def test_claim_label_refuses_what_it_cannot_read(text):
    assert P.claim_label(text) is None


def test_claim_label_never_invents_words():
    text = "1. as an improvement in ornamentin g glass and purifyin g water, substantially as described"
    label, _ = P.claim_label(text)
    claim_words = set(re.findall(r"[a-z]+", text.lower()))
    rejoined = {"ornamenting", "purifying"}
    assert all(w in claim_words or w in rejoined for w in re.findall(r"[a-z]+", label.lower()))
    assert "Ornamenting glass and purifying water" == label


def test_untitled_row_keeps_the_number_label_when_nothing_is_readable(src):
    rec = P.build_record({"publication_number": "US-223815-A", "grant_date": "1880-01-06",
                          "claims": "1. 12 13 14 (fig 2)", "claim_count": 1}, "test")
    assert rec.title == "US 223,815 (untitled in source)" and rec.extra["title_source"] == "number_only"
    assert "title_claim" not in rec.extra


def test_queue_key_is_deterministic_and_rewards_readable_specific_records():
    claims_good = "1. as an improvement in refrigeratin g apparatuses, the following elements in combination " * 5
    a = P.build_record({"publication_number": "US-224048-A", "grant_date": "1881-02-03", "claims": claims_good,
                        "claim_count": 8}, "t")
    b = P.build_record({"publication_number": "US-224048-A", "grant_date": "1881-02-03", "claims": claims_good,
                        "claim_count": 8}, "t")
    assert a.extra["queue_bucket"] == "cooling|1880" and a.extra == b.extra  # 5-year bucket, no randomness
    generic = P.build_record({"publication_number": "US-224049-A", "grant_date": "1881-02-03",
                              "claims": "2. in a grain-binder, the cutter", "claim_count": 1}, "t")
    assert generic.extra["queue_bucket"] == "agri|1880"
    assert a.extra["queue_priority"] > generic.extra["queue_priority"]
    snow = P.build_record({"publication_number": "US-224050-A", "grant_date": "1881-02-03",
                           "claims": "1. a snow-plow, the blade", "claim_count": 1}, "t")
    assert snow.extra["queue_priority"] < generic.extra["queue_priority"]
    assert P.queue_fields(None, None, None, 1881, "claim_label", "x", 1, 1) == {}


def test_retitle_stored_rewrites_derived_titles_in_place(tmp_path):
    from archived import db

    conn = db.connect(tmp_path / "f" / "archived.db")
    try:
        old = RawRecord(source="patents", source_id="US-99038-A", title="US 99,038 (untitled in source)", year=1880,
                        link="https://patents.google.com/patent/US99038A", category="materials",
                        excerpt="1. the manufacture of a white or artificially tinted cement from a mixture of lime",
                        extra={"title_source": "number_only", "excerpt_source": "claims", "category_match": "cement",
                               "category_from": "keywords", "claim_count": 3, "uspto_display": "US 99,038"})
        keep = RawRecord(source="patents", source_id="US-224048-A", title="Printed title", year=1881,
                         link="https://patents.google.com/patent/US224048A", category="cooling",
                         excerpt="1. a cooler", extra={"title_source": "ocr_header", "excerpt_source": "claims"})
        dropped = RawRecord(source="patents", source_id="US-1-A", title="US 1 (untitled in source)", year=1850,
                            link="https://patents.google.com/patent/US1A", excerpt="1. a thing",
                            extra={"title_source": "number_only", "excerpt_source": "claims"})
        db.upsert_project(conn, old)
        db.upsert_project(conn, keep)
        db.upsert_project(conn, dropped, drop_reason="outside years")
        first = P.retitle_stored(conn)
        assert first["examined"] == 2 and first["retitled"] == 1 and first["queue_keys"] == 2
        got = db.find_project(conn, "patents", "US-99038-A")
        assert got["title"] == "Manufacture of a white or artificially tinted cement (from claim 1)"
        assert got["extra"]["title_source"] == "claim_label" and got["extra"]["title_claim"] == 1
        assert got["extra"]["queue_bucket"] == "materials|1880" and "queue_priority" in got["extra"]
        assert db.find_project(conn, "patents", "US-224048-A")["title"] == "Printed title"  # not derived: untouched
        assert db.find_project(conn, "patents", "US-1-A")["title"] == "US 1 (untitled in source)"
        second = P.retitle_stored(conn)  # idempotent
        assert second["retitled"] == 0 and second["queue_keys"] == 0 and second["unchanged"] == 2
    finally:
        conn.close()
