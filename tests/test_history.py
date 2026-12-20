"""The history view: every kept record on a timeline, scored or not.

All rows here are FAKE test fixtures (FAKE-n ids, example.org links).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archived import db, history, server
from archived.models import DIFFICULTY, PAYOFF, WHY_DIED, RawRecord, ScoreCard

BASE = "http://127.0.0.1:8787"
ROWS = [  # (source, title, year, extra)
    ("ciphers", "Fake tablet", -1850, {}),
    ("ciphers", "Fake scroll", -40, {}),
    ("ciphers", "Fake codex", 1450, {"year_approx": True, "year_text": "about 1450"}),
    ("patents", "Fake lamp", 1884, {}),
    ("patents", "Fake electric lamp", 1889, {}),
    ("patents", "Fake stove", 1891, {}),
    ("physics", "Fake paradox", 1905, {}),
    ("medicine", "Fake outbreak", None, {}),
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(tmp_path / "findings"))
    conn = db.connect()
    for i, (source, title, year, extra) in enumerate(ROWS):
        db.upsert_project(conn, RawRecord(source=source, source_id=f"FAKE-{i}", title=title, year=year, extra=extra,
                                          link=f"https://example.org/{i}", excerpt="fake 100% excerpt", category="fake"))
    db.upsert_project(conn, RawRecord(source="patents", source_id="FAKE-99", title="Fake junk lamp", year=1885,
                                      link="https://example.org/99"), drop_reason="fake reason")
    yield conn
    conn.close()


def save_score(conn, project_id: int, values: dict) -> None:
    db.save_score(conn, ScoreCard(project_id=project_id, cost_usd=None, difficulty=DIFFICULTY[0], payoff=PAYOFF[0],
                                  why_it_died=WHY_DIED[0], what_changed="", why_line="", first_test="", physics_risk="",
                                  **values))


def titles(page: dict) -> list[str]:
    return [r["title"] for r in page["rows"]]


def test_everything_kept_is_listed_oldest_first_with_undated_last(conn):
    page = history.timeline(conn)
    assert titles(page) == [t for _, t, _, _ in ROWS]
    assert (page["total"], page["first"], page["last"]) == (8, -1850, 1905)
    assert [(e["label"], e["count"]) for e in page["eras"]] == [
        ("before 1800", 3), ("1800s", 3), ("1900-1949", 1), ("undated", 1)]
    assert page["rows"][2]["year_approx"] is True and "extra_json" not in page["rows"][2]


def test_the_eras_meet_with_no_gap():
    for (_, _, end), (_, start, _) in zip(history.ERAS, history.ERAS[1:]):
        assert start == end + 1
    assert history.ERAS[0][1] is None and history.ERAS[-1][2] is None


def test_counts_apply_every_other_filter(conn):
    page = history.timeline(conn, source="patents", year_from=1880, year_to=1889)
    assert titles(page) == ["Fake lamp", "Fake electric lamp"]
    assert {s["source"]: s["count"] for s in page["sources"]} == {"patents": 2}
    assert [(e["label"], e["from"], e["to"], e["count"]) for e in page["eras"]] == [("1800s", 1800, 1899, 3)]
    assert titles(history.timeline(conn, undated=True)) == ["Fake outbreak"]


def test_several_sources_at_once(conn):
    page = history.timeline(conn, source="physics,ciphers")
    assert titles(page) == ["Fake tablet", "Fake scroll", "Fake codex", "Fake paradox"]
    assert {s["source"]: s["count"] for s in page["sources"]} == {"ciphers": 3, "patents": 3, "physics": 1, "medicine": 1}
    nothing = history.timeline(conn, source="none")
    assert nothing["rows"] == [] and nothing["total"] == 0 and sum(s["count"] for s in nothing["sources"]) == 8
    with pytest.raises(ValueError):
        history.timeline(conn, source="physics,nope")


def test_only_the_hunt(conn):
    ids = {r["title"]: r["id"] for r in conn.execute("SELECT id, title FROM projects")}
    good = dict(solvable_now=60, proof=50, payout=0, market=0, ownable=0, recognition=70, impact=0, crowded=20)
    for title, values in (("Fake paradox", good), ("Fake codex", {**good, "crowded": 90}), ("Fake lamp", good)):
        save_score(conn, ids[title], values)
    db.set_star(conn, ids["Fake scroll"], True)
    save_score(conn, ids["Fake scroll"], {**good, "recognition": 0})
    page = history.timeline(conn, only_hunt=True)
    assert titles(page) == ["Fake scroll", "Fake paradox"]  # a patent counts on money alone; a star always stays
    assert {s["source"]: s["count"] for s in page["sources"]} == {"ciphers": 1, "physics": 1}


def test_search_needs_every_word_and_takes_them_literally(conn):
    assert history.timeline(conn, q="fake " * 12 + "electric")["total"] == 1
    assert titles(history.timeline(conn, q="LAMP electric")) == ["Fake electric lamp"]
    assert history.timeline(conn, q="100%")["total"] == 8
    assert history.timeline(conn, q="1_0")["total"] == 0  # LIKE wildcards are plain text here


def test_pages_join_up(conn):
    first, second = history.timeline(conn, limit=5), history.timeline(conn, offset=5, limit=5)
    assert titles(first) + titles(second) == [t for _, t, _, _ in ROWS] and first["total"] == second["total"] == 8


def test_endpoints(conn):
    pid = conn.execute("SELECT id FROM projects WHERE title = 'Fake stove'").fetchone()[0]
    junk = conn.execute("SELECT id FROM projects WHERE drop_reason IS NOT NULL").fetchone()[0]
    with TestClient(server.create_app(), base_url=BASE) as client:
        assert titles(client.get("/api/history?source=patents&from=1890&to=1899").json()) == ["Fake stove"]
        assert client.get("/api/history?undated=1").json()["total"] == 1
        assert client.get("/api/history?source=nope").status_code in (400, 422)
        assert client.get("/api/history?source=patents,ciphers").json()["total"] == 6
        assert client.get("/api/history?hunt=1").json()["total"] == 0  # nothing is scored here
        assert client.get("/api/history?limit=100000").status_code in (400, 422)
        row = client.get(f"/api/project/{pid}").json()
        assert (row["title"], row["scored"], row["starred"], row["status"]) == ("Fake stove", False, False, "new")
        assert row["link"] == "https://example.org/5" and row["excerpt"]
        assert client.get(f"/api/project/{junk}").status_code == 404
        assert client.get("/api/project/99999").status_code == 404


def test_the_page_has_both_views():
    page = (Path(server.__file__).resolve().parent / "web" / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<main id="history" hidden>', page)
    assert page.count('<a href="#/history"') == 2 and page.count('<a href="#/"') == 2
    for el in ("h-src", "h-from", "h-to", "h-say", "h-era", "h-hunt", "hq", "hsum", "hrows", "hmore"):
        assert page.count(f'id="{el}"') == 1
