"""db.py: schema, dedupe, newest-card-wins, board shape, status, runs, counts.

Fixture records are obviously fake (TEST-* ids, example.org links) and never leave the test.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from archived import db
from archived.models import STAR_STATUS_ALIAS, STATUSES, RawRecord, ScoreCard

SPEC_BOARD_KEYS = {
    "id", "source", "source_label", "source_id", "title", "year", "link", "excerpt", "summary", "category",
    "solvable_now", "proof", "payout", "market", "ownable", "recognition", "impact", "crowded", "achievable", "cost_usd",
    "difficulty", "payoff", "why_it_died", "what_changed", "why_line", "first_test",
    "physics_risk", "obvious_combination", "evidence", "stage", "model", "status", "note", "starred", "needs",
}


def rec(n: int = 1, source: str = "patents", **kw) -> RawRecord:
    base = dict(source=source, source_id=f"TEST-{n}", title=f"Test record {n}", year=1900 + n,
                link=f"https://example.org/test/{n}", excerpt=f"excerpt {n}", category="cooling",
                extra={"n": n})
    base.update(kw)
    return RawRecord(**base)


def card(project_id: int, **kw) -> ScoreCard:
    base = dict(project_id=project_id, solvable_now=80, proof=70, payout=40, ownable=50,
                recognition=30, impact=60, crowded=20, cost_usd=140, difficulty="easy",
                payoff="build", why_it_died="MISSING_ENABLER", what_changed="cheap sensors",
                why_line="sim it, print it", first_test="bench test", physics_risk="low",
                obvious_combination=False, evidence={"proof": "bench measurable"},
                model="test-model", prompt_version="v1", stage="llm")
    base.update(kw)
    return ScoreCard(**base)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_connect_default_path_creates_findings(tmp_path, monkeypatch):
    target = tmp_path / "private" / "findings"
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(target))
    c = db.connect()
    try:
        assert (target / "archived.db").is_file()
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"projects", "scores", "my_status", "source_state", "runs"} <= tables
    finally:
        c.close()


def test_connect_is_idempotent(tmp_path):
    db.connect(tmp_path / "a.db").close()
    c = db.connect(tmp_path / "a.db")
    assert db.counts(c) == {"scanned": 0, "dropped": 0, "scored": 0, "ranked": 0}
    c.close()


def test_upsert_dedupes_and_refreshes(conn):
    pid, new = db.upsert_project(conn, rec(1))
    assert new is True
    pid2, new2 = db.upsert_project(conn, rec(1, excerpt="", extra={"m": 2}, year=None))
    assert (pid2, new2) == (pid, False)
    p = db.get_project(conn, pid)
    assert p["excerpt"] == "excerpt 1"  # empty excerpt does not wipe the stored one
    assert p["year"] == 1901  # None does not wipe the stored year
    assert p["extra"] == {"n": 1, "m": 2}
    assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
    # same source_id in a different source is a different project
    pid3, new3 = db.upsert_project(conn, rec(1, source="ciphers"))
    assert new3 and pid3 != pid


def test_drop_reason_recorded_and_never_cleared(conn):
    pid, _ = db.upsert_project(conn, rec(1), drop_reason="physics gate: perpetual motion")
    db.upsert_project(conn, rec(1))  # re-seen without a reason
    assert db.get_project(conn, pid)["drop_reason"] == "physics gate: perpetual motion"
    pid2, _ = db.upsert_project(conn, rec(2))
    db.set_drop_reason(conn, pid2, "junk")
    assert db.get_project(conn, pid2)["drop_reason"] == "junk"
    with pytest.raises(KeyError):
        db.set_drop_reason(conn, 999, "x")


@pytest.mark.parametrize("bad", [
    {"source": "nope"},
    {"source_id": ""},
    {"title": "  "},
    {"link": "javascript:alert(1)"},
    {"link": ""},
    {"year": "1900"},
])
def test_upsert_rejects_bad_records(conn, bad):
    with pytest.raises(ValueError):
        db.upsert_project(conn, rec(1, **bad))


def test_get_project_and_record_roundtrip(conn):
    r = rec(3)
    pid, _ = db.upsert_project(conn, r)
    p = db.get_project(conn, pid)
    assert p["source_id"] == "TEST-3" and p["extra"] == {"n": 3} and p["drop_reason"] is None
    assert db.record_from_project(p) == r
    assert db.get_project(conn, 12345) is None
    assert db.find_project(conn, "patents", "TEST-3")["id"] == pid


def test_projects_to_score(conn):
    ids = [db.upsert_project(conn, rec(i))[0] for i in range(1, 7)]
    db.upsert_project(conn, rec(7), drop_reason="junk")
    db.upsert_project(conn, rec(8, source="ciphers"))
    db.save_score(conn, card(ids[0], prompt_version="v2"))  # current: skip
    db.save_score(conn, card(ids[1], prompt_version="v1"))  # stale: rescore
    db.set_status(conn, ids[2], "skipped")  # user skipped: don't spend calls
    db.set_status(conn, ids[3], "dead")

    got = [p["id"] for p in db.projects_to_score(conn, "v2", limit=100)]
    assert ids[0] not in got and ids[2] not in got and ids[3] not in got
    # no source given: sources interleaved round-robin, each oldest first (SOURCES order: ciphers before patents)
    assert got == [8, ids[1], ids[4], ids[5]]
    assert [p["id"] for p in db.projects_to_score(conn, "v2", 100, source="patents")] == [ids[1], ids[4], ids[5]]
    assert len(got) == 4  # + the cipher; dropped one excluded
    assert [p["source"] for p in db.projects_to_score(conn, "v2", 100, source="ciphers")] == ["ciphers"]
    assert len(db.projects_to_score(conn, "v2", limit=2)) == 2
    assert db.projects_to_score(conn, "v2", limit=0) == []
    # a newer card with another version wins over an older current one
    db.save_score(conn, card(ids[0], prompt_version="v1"))
    assert ids[0] in [p["id"] for p in db.projects_to_score(conn, "v2", 100)]


def test_save_score_newest_wins_and_history_kept(conn):
    pid, _ = db.upsert_project(conn, rec(1))
    first = db.save_score(conn, card(pid, proof=10))
    second = db.save_score(conn, card(pid, proof=90, stage="verified", model="verifier",
                                      evidence={"sources": ["https://example.org/ev"]},
                                      obvious_combination=True, cost_usd=None))
    assert second > first
    latest = db.latest_score(conn, pid)
    assert latest["proof"] == 90 and latest["stage"] == "verified"
    assert latest["obvious_combination"] is True and latest["cost_usd"] is None
    assert latest["evidence"] == {"sources": ["https://example.org/ev"]}
    assert [c["proof"] for c in db.score_history(conn, pid)] == [10, 90]
    assert db.latest_score(conn, 999) is None


@pytest.mark.parametrize("bad", [
    {"proof": 101}, {"crowded": -1}, {"impact": None}, {"difficulty": "trivial"},
    {"payoff": "money"}, {"why_it_died": "BAD_LUCK"}, {"stage": "magic"}, {"cost_usd": -5},
])
def test_save_score_validates(conn, bad):
    pid, _ = db.upsert_project(conn, rec(1))
    with pytest.raises(ValueError):
        db.save_score(conn, card(pid, **bad))


def test_save_score_coerces_floats_and_needs_project(conn):
    pid, _ = db.upsert_project(conn, rec(1))
    db.save_score(conn, card(pid, proof=70.6, cost_usd=99.5))
    s = db.latest_score(conn, pid)
    assert s["proof"] == 71 and isinstance(s["proof"], int)
    with pytest.raises(KeyError):
        db.save_score(conn, card(404))


def test_old_topics_move_once_and_keep_their_scores(conn):
    def old(n, source, category, source_id):
        pid, _ = db.upsert_project(conn, rec(n, source="physics", category=category))
        conn.execute("UPDATE projects SET source = ?, source_id = ? WHERE id = ?", (source, source_id, pid))
        return pid

    plate = old(1, "skyplates", "variable", "KIC 1")
    sky = old(2, "physics", "astronomy", "enwiki:1")
    sky_report = old(3, "physics", "astronomy", "osti:1")
    report = old(4, "physics", "physics", "osti:2")
    script = old(5, "ciphers", "script", "enwiki:2")
    stay = [old(6, "physics", "physics", "enwiki:3"), old(7, "ciphers", "cipher", "enwiki:4")]
    conn.execute("INSERT INTO source_state (source, state_json, updated_at) VALUES ('skyplates', '{\"n\": 1}', 'x')")
    conn.commit()
    db.save_score(conn, card(plate, proof=42))
    db.set_status(conn, plate, "working", "my note")

    assert db.migrate_topics(conn) == 5
    now = {r["id"]: (r["source"], r["category"]) for r in conn.execute("SELECT id, source, category FROM projects")}
    assert now == {plate: ("astronomy", "variable"), sky: ("astronomy", "open question"),
                   sky_report: ("astronomy", "forgotten report"), report: ("physics", "forgotten report"),
                   script: ("languages", "script"), stay[0]: ("physics", "physics"), stay[1]: ("ciphers", "cipher")}
    row = next(r for r in db.board(conn, include_hidden=True) if r["id"] == plate)
    assert row["proof"] == 42 and row["status"] == "working" and row["note"] == "my note"
    assert [r["source"] for r in conn.execute("SELECT source FROM source_state")] == ["astronomy"]
    assert db.migrate_topics(conn) == 0  # nothing left to move


def test_board_shape_and_rules(conn):
    a, _ = db.upsert_project(conn, rec(1))
    b, _ = db.upsert_project(conn, rec(2, source="astronomy", category=None))
    c, _ = db.upsert_project(conn, rec(3), drop_reason="junk")
    d, _ = db.upsert_project(conn, rec(4))  # never scored
    db.save_score(conn, card(c))  # dropped stays off the board even with a card
    db.save_score(conn, card(b, proof=5))
    db.save_score(conn, card(a, proof=1))
    db.save_score(conn, card(a, proof=99, why_line="newest"))
    rows = db.board(conn)
    assert [r["id"] for r in rows] == [a, b]
    row = rows[0]
    assert set(row) == SPEC_BOARD_KEYS
    assert row["proof"] == 99 and row["why_line"] == "newest"
    assert row["source_label"] == "PATENT" and rows[1]["source_label"] == "ASTRONOMY"
    assert row["status"] == "new" and row["note"] is None
    assert row["obvious_combination"] is False and row["evidence"] == {"proof": "bench measurable"}
    assert row["link"] == "https://example.org/test/1"

    db.set_status(conn, b, "dead", "plate flaw")
    assert [r["id"] for r in db.board(conn)] == [a]
    hidden = db.board(conn, include_hidden=True)
    assert [r["id"] for r in hidden] == [a, b]
    assert hidden[1]["status"] == "dead" and hidden[1]["note"] == "plate flaw"
    assert d not in [r["id"] for r in hidden]


def test_set_status_notes(conn):
    pid, _ = db.upsert_project(conn, rec(1))
    db.set_status(conn, pid, "skipped", "try the mesh")
    db.set_status(conn, pid, "working")  # note kept
    assert db.get_status(conn, pid) == {"status": "working", "note": "try the mesh", "starred": False}
    db.set_status(conn, pid, "working", "")  # cleared
    assert db.get_status(conn, pid) == {"status": "working", "note": None, "starred": False}
    with pytest.raises(ValueError):
        db.set_status(conn, pid, "favourite")
    with pytest.raises(KeyError):
        db.set_status(conn, 999, "working")
    with pytest.raises(KeyError):
        db.set_status(conn, 999, "starred")
    assert db.get_status(conn, 998) == {"status": "new", "note": None, "starred": False}


def test_starred_is_not_a_status_any_more():
    assert "starred" not in STATUSES and STAR_STATUS_ALIAS == "starred"
    assert "new" in STATUSES and "working" in STATUSES


def test_set_star_is_independent_of_status_and_note(conn):
    pid, _ = db.upsert_project(conn, rec(1))
    db.save_score(conn, card(pid))
    db.set_star(conn, pid, True)  # no status row yet: one is made with status "new"
    assert db.get_status(conn, pid) == {"status": "new", "note": None, "starred": True}
    db.set_status(conn, pid, "working", "bench first")
    assert db.get_status(conn, pid) == {"status": "working", "note": "bench first", "starred": True}
    row = db.board(conn)[0]
    assert row["status"] == "working" and row["starred"] is True and row["note"] == "bench first"
    db.set_star(conn, pid, False)
    assert db.get_status(conn, pid) == {"status": "working", "note": "bench first", "starred": False}
    assert db.board(conn)[0]["starred"] is False
    db.set_star(conn, pid, True)
    db.set_status(conn, pid, "dead")  # a status change keeps the star
    assert db.get_status(conn, pid)["starred"] is True
    with pytest.raises(KeyError):
        db.set_star(conn, 999, True)
    for bad in (1, 0, "true", None):
        with pytest.raises(ValueError):
            db.set_star(conn, pid, bad)


def test_status_starred_is_an_alias_for_the_star(conn):
    pid, _ = db.upsert_project(conn, rec(1))
    db.set_status(conn, pid, "working", "keep me")
    db.set_status(conn, pid, "starred")  # stars it; the status and the note stay
    assert db.get_status(conn, pid) == {"status": "working", "note": "keep me", "starred": True}
    db.set_status(conn, pid, "starred", "new note")  # a given note still applies
    assert db.get_status(conn, pid) == {"status": "working", "note": "new note", "starred": True}
    db.set_status(conn, pid, "starred", "")
    assert db.get_status(conn, pid) == {"status": "working", "note": None, "starred": True}
    other, _ = db.upsert_project(conn, rec(2))
    db.set_status(conn, other, "starred", "fresh")  # no status row yet: "new" and starred
    assert db.get_status(conn, other) == {"status": "new", "note": "fresh", "starred": True}
    assert conn.execute("SELECT COUNT(*) FROM my_status WHERE status = 'starred'").fetchone()[0] == 0


def test_board_starred_only(conn):
    ids = []
    for n in range(1, 5):
        pid, _ = db.upsert_project(conn, rec(n))
        db.save_score(conn, card(pid))
        ids.append(pid)
    a, b, c, d = ids
    db.set_star(conn, a, True)
    db.set_star(conn, c, True)
    db.set_status(conn, c, "skipped")
    db.set_status(conn, d, "working")
    assert [r["id"] for r in db.board(conn, starred_only=True)] == [a]  # skipped c stays hidden
    assert [r["id"] for r in db.board(conn, include_hidden=True, starred_only=True)] == [a, c]
    assert [r["starred"] for r in db.board(conn, include_hidden=True)] == [True, False, True, False]


def test_source_state_roundtrip(conn):
    assert db.get_source_state(conn, "patents") == {}
    db.set_source_state(conn, "patents", {"cursor": 10, "done": ["cooling"]})
    db.set_source_state(conn, "patents", {"cursor": 20, "done": ["cooling"]})
    assert db.get_source_state(conn, "patents") == {"cursor": 20, "done": ["cooling"]}


def test_runs_count_calls(conn):
    run = db.start_run(conn, "find-more --limit 5", 25)
    assert db.add_calls(conn, run) == 1
    assert db.add_calls(conn, run, 3) == 4
    db.finish_run(conn, run, "ok")
    r = db.get_run(conn, run)
    assert r["max_calls"] == 25 and r["calls_used"] == 4 and r["notes"] == "ok"
    with pytest.raises(KeyError):
        db.add_calls(conn, 999)


def test_counts(conn):
    a, _ = db.upsert_project(conn, rec(1))
    b, _ = db.upsert_project(conn, rec(2))
    db.upsert_project(conn, rec(3), drop_reason="junk")
    db.upsert_project(conn, rec(4))
    db.save_score(conn, card(a))
    db.save_score(conn, card(b))
    db.set_status(conn, b, "skipped")
    assert db.counts(conn) == {"scanned": 4, "dropped": 1, "scored": 2, "ranked": 1}


def test_foreign_keys_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO my_status (project_id, status, updated_at) VALUES (77, 'new', 'x')")


def test_memory_db():
    c = db.connect(":memory:")
    pid, _ = db.upsert_project(c, rec(1))
    db.save_score(c, replace(card(pid), proof=50))
    assert len(db.board(c)) == 1
    c.close()


def test_year_notes_unscored_count_and_unscored_only(conn):
    approx, _ = db.upsert_project(conn, RawRecord(source="ciphers", source_id="A-1", title="a", year=1400,
                                                  link="https://example.org/a",
                                                  extra={"year_approx": True, "year_text": "1400s"}))
    exact, _ = db.upsert_project(conn, RawRecord(source="ciphers", source_id="A-2", title="b", year=1625,
                                                 link="https://example.org/b", extra={"year_approx": False}))
    db.upsert_project(conn, RawRecord(source="ciphers", source_id="A-3", title="c", year=None,
                                      link="https://example.org/c", extra={"year_approx": True}))
    assert db.year_notes(conn) == {approx: {"year_approx": True, "year_text": "1400s"}}
    assert db.count_unscored(conn) == 3
    db.save_score(conn, card(approx, prompt_version="old"))
    db.set_status(conn, exact, "skipped")
    assert db.count_unscored(conn) == 1  # scored and skipped ones are not waiting
    ids = [p["id"] for p in db.projects_to_score(conn, "new", 10)]
    only_new = [p["id"] for p in db.projects_to_score(conn, "new", 10, unscored_only=True)]
    assert approx in ids and approx not in only_new and len(only_new) == 1


def test_market_and_summary_roundtrip_and_null_market(conn):
    a, _ = db.upsert_project(conn, rec(1))
    b, _ = db.upsert_project(conn, rec(2))
    db.save_score(conn, card(a, market=85, summary="A fog net. Cheap mesh makes it doable now."))
    db.save_score(conn, card(b))  # no market given: an unknown market, stored as NULL
    rows = {r["id"]: r for r in db.board(conn)}
    assert rows[a]["market"] == 85 and rows[a]["summary"] == "A fog net. Cheap mesh makes it doable now."
    assert rows[b]["market"] is None and rows[b]["summary"] == ""
    assert db.latest_score(conn, b)["market"] is None
    with pytest.raises(ValueError):
        db.save_score(conn, card(a, market=101))
    with pytest.raises(ValueError):
        db.save_score(conn, card(a, proof=None))  # only market may be unknown


# The CREATE statements of the first release (archived/db.py at v1, score columns rendered),
# copied verbatim: the database a fresh install of that code made, before market and summary.
OLD_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  source_id TEXT NOT NULL,
  title TEXT NOT NULL,
  year INTEGER,
  link TEXT NOT NULL,
  excerpt TEXT NOT NULL DEFAULT '',
  category TEXT,
  extra_json TEXT NOT NULL DEFAULT '{}',
  drop_reason TEXT,
  fetched_at TEXT NOT NULL,
  UNIQUE(source, source_id)
);
CREATE TABLE IF NOT EXISTS scores (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  solvable_now INTEGER NOT NULL,
  proof INTEGER NOT NULL,
  payout INTEGER NOT NULL,
  ownable INTEGER NOT NULL,
  recognition INTEGER NOT NULL,
  impact INTEGER NOT NULL,
  crowded INTEGER NOT NULL,
  cost_usd INTEGER,
  difficulty TEXT NOT NULL,
  payoff TEXT NOT NULL,
  why_it_died TEXT NOT NULL,
  what_changed TEXT NOT NULL DEFAULT '',
  why_line TEXT NOT NULL DEFAULT '',
  first_test TEXT NOT NULL DEFAULT '',
  physics_risk TEXT NOT NULL DEFAULT '',
  obvious_combination INTEGER NOT NULL DEFAULT 0,
  evidence_json TEXT NOT NULL DEFAULT '{}',
  model TEXT NOT NULL DEFAULT '',
  prompt_version TEXT NOT NULL DEFAULT '',
  stage TEXT NOT NULL,
  scored_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scores_by_project ON scores(project_id, id);
CREATE TABLE IF NOT EXISTS my_status (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id),
  status TEXT NOT NULL,
  note TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_state (
  source TEXT PRIMARY KEY,
  state_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  command TEXT NOT NULL,
  max_calls INTEGER NOT NULL,
  calls_used INTEGER NOT NULL DEFAULT 0,
  notes TEXT
);
PRAGMA user_version = 1;
"""


def _old_db(path):
    """A findings DB made by the v1 code: two projects (one dropped), three cards, a status, state, a run."""
    old = sqlite3.connect(str(path))
    old.executescript(OLD_SCHEMA_V1)
    old.executescript("""
    INSERT INTO projects VALUES (1, 'patents', 'TEST-1', 'Old test record', 1930, 'https://example.org/test/1',
      'old excerpt', 'cooling', '{"n": 1}', NULL, '2026-12-01T00:00:00+00:00');
    INSERT INTO projects VALUES (2, 'ciphers', 'TEST-2', 'Dropped test record', NULL, 'https://example.org/test/2',
      '', NULL, '{}', 'junk', '2026-12-01T00:00:00+00:00');
    INSERT INTO scores VALUES (1, 1, 10, 20, 30, 40, 50, 60, 70, 140, 'easy', 'build', 'MISSING_ENABLER',
      'old change', 'old why', 'old test', 'none', 0, '{"reasons": {"proof": "old"}}', 'old-model',
      'score-v2-2026-12-20', 'llm', '2026-12-02T00:00:00+00:00');
    INSERT INTO scores VALUES (2, 1, 11, 21, 31, 41, 51, 61, 71, NULL, 'hard', 'patent?', 'UNKNOWN',
      '', 'newest old card', '', '', 1, '{}', 'old-model', 'score-v2-2026-12-20', 'verified',
      '2026-12-03T00:00:00+00:00');
    INSERT INTO scores VALUES (3, 2, 1, 1, 1, 1, 1, 1, 1, 0, 'easy', 'name it', 'UNKNOWN', '', 'x', '', '', 0,
      '{}', 'code', 'code-v1-2026-12-20', 'code', '2026-12-02T00:00:00+00:00');
    INSERT INTO my_status VALUES (1, 'starred', 'my old note', '2026-12-04T00:00:00+00:00');
    INSERT INTO source_state VALUES ('patents', '{"cursor": 7}', '2026-12-04T00:00:00+00:00');
    INSERT INTO runs VALUES (1, '2026-12-01T00:00:00+00:00', 'find-more', 25, 3, 'ok');
    """)
    old.commit()
    before = {t: [tuple(r) for r in old.execute(f"SELECT * FROM {t} ORDER BY 1")]
              for t in ("projects", "scores", "my_status", "source_state", "runs")}
    old.close()
    return before


def test_old_schema_db_is_migrated_in_place_and_keeps_every_row(tmp_path):
    path = tmp_path / "findings" / "archived.db"
    path.parent.mkdir()
    before = _old_db(path)

    c = db.connect(path)
    try:
        cols = {r[1]: r for r in c.execute("PRAGMA table_info(scores)")}
        assert "market" in cols and "summary" in cols
        assert cols["market"][3] == 0  # NULL allowed: old cards have no market
        assert cols["summary"][3] == 1 and cols["summary"][4] == "''"
        assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        # every old row is still there, unchanged, with NULL market and "" summary added at the end
        for table, rows in before.items():
            now = [tuple(r) for r in c.execute(f"SELECT * FROM {table} ORDER BY 1")]
            if table == "scores":
                assert now == [(*r, None, "", None) for r in rows]
            elif table == "my_status":  # status 'starred' -> 'new' + starred 1, the rest unchanged
                assert now == [(r[0], "new" if r[1] == "starred" else r[1], *r[2:], int(r[1] == "starred"))
                               for r in rows]
            else:
                assert now == rows, table
        rows = db.board(c, include_hidden=True)
        assert [r["id"] for r in rows] == [1]  # the dropped record stays off the board
        r = rows[0]
        assert r["why_line"] == "newest old card" and r["market"] is None and r["summary"] == ""
        # the old "starred" status became the star flag; the note (and updated_at) stay
        assert r["status"] == "new" and r["starred"] is True and r["note"] == "my old note"
        assert r["obvious_combination"] is True
        assert db.counts(c) == {"scanned": 2, "dropped": 1, "scored": 1, "ranked": 1}
        assert db.get_source_state(c, "patents") == {"cursor": 7}
        # new cards go in next to the old ones
        db.save_score(c, card(1, market=60, summary="Plain words."))
        assert db.board(c)[0]["market"] == 60 and len(db.score_history(c, 1)) == 3
    finally:
        c.close()

    # connecting again (and migrate() itself) is a no-op on a current database
    c = db.connect(path)
    try:
        assert db.migrate(c) == []
        assert c.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == 4
    finally:
        c.close()


def test_migrate_reports_what_it_added(tmp_path):
    path = tmp_path / "old.db"
    _old_db(path)
    raw = sqlite3.connect(str(path))
    try:
        assert db.migrate(raw) == ["scores.market", "scores.summary", "scores.achievable", "my_status.starred"]
        assert db.migrate(raw) == []
        assert raw.execute("SELECT COUNT(*) FROM scores WHERE market IS NULL AND summary = ''").fetchone()[0] == 3
    finally:
        raw.close()


def test_two_connections_migrate_the_same_old_db(tmp_path):
    path = tmp_path / "old.db"
    _old_db(path)
    first, second = sqlite3.connect(str(path), timeout=5), sqlite3.connect(str(path), timeout=5)
    try:
        assert db.migrate(first) == ["scores.market", "scores.summary", "scores.achievable", "my_status.starred"]
        assert db.migrate(second) == []  # the re-check under the write lock sees the new columns
        assert db.migrate_star(first) == 1
        assert db.migrate_star(second) == 0
    finally:
        first.close()
        second.close()


def test_migrate_star_turns_the_old_status_into_the_flag_once(tmp_path):
    path = tmp_path / "old.db"
    _old_db(path)
    raw = sqlite3.connect(str(path))
    raw.row_factory = sqlite3.Row
    try:
        db.migrate(raw)
        assert db.migrate_star(raw) == 1
        row = raw.execute("SELECT * FROM my_status WHERE project_id = 1").fetchone()
        assert (row["status"], row["starred"], row["note"]) == ("new", 1, "my old note")
        assert row["updated_at"] == "2026-12-04T00:00:00+00:00"  # a data step, not a change of mine
        assert db.migrate_star(raw) == 0  # idempotent: nothing left to convert
        assert raw.execute("SELECT COUNT(*) FROM my_status WHERE status = 'starred'").fetchone()[0] == 0
    finally:
        raw.close()


def test_connect_converts_a_starred_status_written_later(tmp_path):
    # e.g. older code opened the upgraded file and wrote status 'starred' again: the next connect fixes it
    path = tmp_path / "t.db"
    c = db.connect(path)
    a, _ = db.upsert_project(c, rec(1))
    b, _ = db.upsert_project(c, rec(2))
    db.set_status(c, b, "working")
    db.set_star(c, b, True)
    c.execute("INSERT INTO my_status (project_id, status, note, updated_at) VALUES (?, 'starred', 'n', 'x')", (a,))
    c.commit()
    c.close()
    c = db.connect(path)
    try:
        assert db.get_status(c, a) == {"status": "new", "note": "n", "starred": True}
        assert db.get_status(c, b) == {"status": "working", "note": None, "starred": True}  # untouched
        assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION == 4
    finally:
        c.close()
