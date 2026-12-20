"""End to end, offline: cli <-> pipeline <-> sources <-> server, plus BCE years.

Imports the real fixture and seed files of every source with ARCHIVED_SCORER=none
(code-only cards, no model calls, no network), then checks the CLI board, the
server API and a SOLVE brief.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from archived import cli, db, ranking
from archived.models import SOURCES

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
SEEDS = ROOT / "archived" / "sources" / "data"

IMPORTS = [
    ("math", SEEDS / "math_seed.json"),
    ("patents", FIX / "patents_sample.jsonl"),
    ("ciphers", SEEDS / "ciphers_seed.json"),
    ("prizes", SEEDS / "prizes_seed.json"),
    ("physics", SEEDS / "physics_seed.json"),
    ("medicine", SEEDS / "medicine_seed.json"),
    ("astronomy", SEEDS / "skyplates_seed.json"),
    ("astronomy", SEEDS / "astronomy_seed.json"),
    ("languages", SEEDS / "languages_seed.json"),
]


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(tmp_path / "findings"))
    monkeypatch.setenv("ARCHIVED_SCORER", "none")
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.chdir(tmp_path)

    import httpx

    def no_network(*args, **kwargs):
        raise AssertionError("integration tests must not touch the network")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    return tmp_path / "findings"


def _import_all(capsys) -> None:
    for source, path in IMPORTS:
        assert path.is_file(), path
        assert cli.main(["import", "--source", source, str(path)]) == 0
    capsys.readouterr()


def test_every_source_is_registered():
    from archived.sources import all_sources

    assert [s.name for s in all_sources()] == list(SOURCES)


def test_import_score_top_brief_end_to_end(offline, capsys):
    _import_all(capsys)
    conn = db.connect()
    try:
        counts = db.counts(conn)
        rows = db.board(conn)
        by_source = {s: [r for r in rows if r["source"] == s] for s in SOURCES}
        stored = {(r["source"], r["source_id"]): r["link"] for r in rows}
        projects = {(p["source"], p["source_id"]): p["link"]
                    for p in (db.get_project(conn, r["id"]) for r in rows)}
    finally:
        conn.close()
    assert counts["ranked"] == len(rows) > 0
    for source in SOURCES:
        assert by_source[source], f"no {source} rows on the board"
    # links on the board are exactly the stored record links
    assert stored == projects
    assert all(link.startswith(("http://", "https://")) for link in stored.values())
    # code-only cards: stage "code", model "code"
    assert {r["stage"] for r in rows} == {"code"}

    assert cli.main(["top", "--n", "5"]) == 0
    out = capsys.readouterr().out
    assert "NEXT" in out and "5 shown of" in out
    assert cli.main(["top", "--n", "3", "--rank-by", "money,recognition", "--source", "prizes"]) == 0
    assert "PRIZE" in capsys.readouterr().out

    top = ranking.rank(rows, [], {})[0]
    assert cli.main(["brief", str(top["id"])]) == 0
    briefs = list((offline / "briefs").glob(f"{top['id']}-*.md"))
    assert len(briefs) == 1 and top["link"] in briefs[0].read_text(encoding="utf-8")


def test_reimport_is_deduped_and_not_rescored(offline, capsys):
    _import_all(capsys)
    conn = db.connect()
    before = db.counts(conn)
    n_scores = conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
    conn.close()
    _import_all(capsys)
    conn = db.connect()
    try:
        assert db.counts(conn) == before
        assert conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == n_scores
    finally:
        conn.close()


def test_server_reads_the_same_board(offline, capsys):
    from fastapi.testclient import TestClient

    from archived.server import create_app

    _import_all(capsys)
    client = TestClient(create_app(), base_url="http://127.0.0.1")
    board = client.get("/api/board").json()
    weights = client.get("/api/weights").json()
    counts = client.get("/api/counts").json()
    assert counts["ranked"] == len(board) > 0
    assert set(weights["categories"]) == set(SOURCES)
    assert weights["cheapness"]["at_1usd"] == ranking.CHEAPNESS_AT_1USD
    assert weights["cheapness"]["per_decade"] == ranking.CHEAPNESS_PER_DECADE
    assert "_pipeline" not in weights["categories"]
    first = board[0]
    brief = client.get(f"/api/brief/{first['id']}")
    assert brief.status_code == 200 and first["link"] in brief.text


def test_find_more_all_sources_reports_unavailable_without_network(offline, monkeypatch, capsys):
    """With no network every live source fails; the run says so instead of inventing records."""
    from archived.sources.base import SourceUnavailable

    def down(self, limit, state):
        raise SourceUnavailable(f"{self.name}: offline in tests")

    from archived.sources import all_sources

    for src in all_sources():
        monkeypatch.setattr(type(src), "fetch", down)
    code = cli.main(["find-more", "--limit", "8"])
    err = capsys.readouterr().err
    assert code == cli.EXIT_ERROR
    assert "source unavailable" in err and "offline in tests" in err


def test_score_source_flag_is_passed_through(offline, monkeypatch, capsys):
    seen = {}

    def run_score(conn, max_calls, source=None):
        seen.update(max_calls=max_calls, source=source)
        return {"scored": 0}

    mod = types.ModuleType("archived.pipeline")
    mod.run_score = run_score
    monkeypatch.setitem(sys.modules, "archived.pipeline", mod)
    assert cli.main(["score", "--source", "sky plates", "--max-calls", "3"]) == 0
    assert seen == {"max_calls": 3, "source": "astronomy"}
    assert cli.main(["score"]) == 0
    assert seen == {"max_calls": 25, "source": None}


# ----------------------------------------------------------------------------- BCE years


@pytest.mark.parametrize("text, want", [
    ("1800-1950", (1800, 1950)),
    ("1900-", (1900, None)),
    ("-1950", (None, 1950)),
    ("1900", (1900, 1900)),
    ("1800..1950", (1800, 1950)),
    ("1950-1800", (1800, 1950)),
    ("500BCE-1950", (-500, 1950)),
    ("500 BC - 1950", (-500, 1950)),
    ("-500..1950", (-500, 1950)),
    ("1800BC-1450BC", (-1800, -1450)),
    ("-500--100", (-500, -100)),
    ("1800 to 1950", (1800, 1950)),
])
def test_parse_years_text(text, want):
    assert ranking.parse_years(text) == want


@pytest.mark.parametrize("bad", ["abc", "1800-x", "-", ".."])
def test_parse_years_rejects_junk(bad):
    with pytest.raises(ValueError):
        ranking.parse_years(bad)


def test_format_year():
    assert ranking.format_year(-1800) == "1800 BCE"
    assert ranking.format_year(1930) == "1930"
    assert ranking.format_year(None) == "?"
    assert ranking.format_year(None, "unknown") == "unknown"


def test_years_filter_includes_bce_rows():
    rows = [
        {"id": 1, "title": "Linear A", "year": -1800, "source": "ciphers"},
        {"id": 2, "title": "Voynich", "year": 1400, "source": "ciphers"},
        {"id": 3, "title": "Undated", "year": None, "source": "ciphers"},
    ]
    f = ranking.make_filters(years="2000BCE-1500")
    assert [r["id"] for r in rows if ranking.passes(r, f)] == [1, 2]
    f = ranking.make_filters(years="1000-")
    assert [r["id"] for r in rows if ranking.passes(r, f)] == [2]


def test_cli_top_prints_bce(offline, capsys):
    from archived.models import RawRecord, ScoreCard

    conn = db.connect()
    pid, _ = db.upsert_project(conn, RawRecord(source="ciphers", source_id="TEST-bce", title="Old script",
                                               year=-1800, link="https://example.org/bce"))
    db.save_score(conn, ScoreCard(project_id=pid, solvable_now=50, proof=50, payout=50, ownable=50,
                                  recognition=50, impact=50, crowded=50, cost_usd=0, difficulty="extreme",
                                  payoff="name it", why_it_died="UNKNOWN", what_changed="w", why_line="y",
                                  first_test="t", physics_risk="none", model="m", prompt_version="v",
                                  stage="llm"))
    conn.close()
    assert cli.main(["top", "--years=2000BCE-0"]) == 0
    out = capsys.readouterr().out
    assert "1800 BCE" in out and "years 2000 BCE-0" in out


def test_server_find_more_runs_the_real_pipeline(offline, monkeypatch, capsys):
    """FIND MORE in the UI -> real run_find_more -> sources -> stages 0-2 -> board."""
    from fastapi.testclient import TestClient

    from archived.server import create_app
    from archived.sources import all_sources, get_source
    from archived.sources.base import SourceUnavailable

    seed = get_source("prizes").import_file(SEEDS / "prizes_seed.json")

    def prizes_fetch(self, limit, state):
        seen = set(state.get("seen", []))
        fresh = [r for r in seed if r.source_id not in seen][:limit]
        return fresh, {"seen": sorted(seen | {r.source_id for r in fresh})}

    def down(self, limit, state):
        raise SourceUnavailable(f"{self.name}: offline in tests")

    for src in all_sources():
        monkeypatch.setattr(type(src), "fetch", prizes_fetch if src.name == "prizes" else down)

    app = create_app()
    client = TestClient(app, base_url="http://127.0.0.1")
    # limit 150 over 7 sources = 21 each (patents run only when asked for by name), more than the 19 seed prizes
    job = client.post("/api/find-more", json={"limit": 150, "max_calls": 0}).json()
    app.state.jobs.join(job["id"], timeout=60)
    done = client.get(f"/api/jobs/{job['id']}").json()
    assert done["status"] == "done", done
    result = done["result"]
    assert result["fetched"] == len(seed) and result["new"] == len(seed)
    assert set(result["unavailable"]) == {"math", "physics", "astronomy", "medicine", "ciphers", "languages"}
    board = client.get("/api/board").json()
    kept = [r for r in seed if get_source("prizes").prefilter(r)[0]]
    assert {r["source_id"] for r in board} == {r.source_id for r in kept}
    # a second press finds nothing new and re-scores nothing
    job2 = client.post("/api/find-more", json={"limit": 40, "max_calls": 0}).json()
    app.state.jobs.join(job2["id"], timeout=60)
    again = client.get(f"/api/jobs/{job2['id']}").json()["result"]
    assert again["new"] == 0 and again["scored"] == 0
