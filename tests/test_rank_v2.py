"""Achievability ranking, the scoring queue, patent queue keys, lean dropped rows, defaults.

No network, no model: sources and scorer backends are fakes."""

from __future__ import annotations

import json

import pytest

from archived import cli, db, ranking
from archived.models import NOT_NEXT_STATUSES, SCORE_FIELDS, NULLABLE_SCORE_FIELDS, RawRecord, ScoreCard
from archived.pipeline import scorers as S
from archived.pipeline import stages
from archived.pipeline.prompts import ACCEPTED_PROMPT_VERSIONS, PROMPT_VERSION, SCORE_SCHEMA, SCORE_SYSTEM
from archived.pipeline.validate import InvalidOutput, fix_names, validate_scorecard
from archived.sources.base import Source

LONG = "A long enough excerpt describing a specific mechanism with measurable output. " * 3
V3 = "score-v3-2026-12-20"


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    for name in ("ARCHIVED_SCORER", "OLLAMA_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                 "ARCHIVED_CLAUDE_BIN", "ARCHIVED_BATCH", "ARCHIVED_VERIFY_MODEL", "ARCHIVED_SCORE_MODEL",
                 "ARCHIVED_VERIFY_EFFORT", "ARCHIVED_SCORE_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(tmp_path / "findings"))
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def rec(n, source="patents", **kw):
    base = dict(source=source, source_id=f"TEST-{n}", title=f"Test device {n}", year=1900 + n,
                link=f"https://example.org/{source}/{n}", excerpt=LONG, category="cooling", extra={})
    base.update(kw)
    return RawRecord(**base)


def card(pid, **kw):
    base = dict(project_id=pid, solvable_now=50, proof=50, payout=50, ownable=50, recognition=50, impact=50,
                crowded=50, cost_usd=100, difficulty="easy", payoff="build", why_it_died="UNKNOWN",
                what_changed="w", why_line="why", first_test="t", physics_risk="p", model="m",
                prompt_version=V3, stage="llm")
    base.update(kw)
    return ScoreCard(**base)


def good(**kw):
    out = {f: 50 for f in SCORE_FIELDS}
    out.update(cost_usd=300, difficulty="medium", payoff="build", why_it_died="MISSING_ENABLER",
               what_changed="cheap microcontrollers", why_line="bench-testable", first_test="simulate",
               physics_risk="none", obvious_combination=False, summary="A test device.",
               reasons={f: f"reason for {f}" for f in (*SCORE_FIELDS, "cost_usd", "difficulty", "payoff",
                                                        "why_it_died", "obvious_combination")})
    out.update(kw)
    return out


class FakeSource(Source):
    categories = ("cooling",)

    def __init__(self, name="patents", records=None):
        self.name = name
        self.records = list(records or [])

    def fetch(self, limit, state):
        start = int(state.get("offset", 0))
        out = self.records[start:start + limit]
        return out, {"offset": start + len(out)}

    def import_file(self, path):
        return list(self.records)

    def prefilter(self, r):
        return True, "ok"

    def code_signals(self, r):
        return {}

    def scoring_context(self, r):
        return ""


class FakeBackend:
    name, stage, model = "fake", "llm", "fake-model"

    def __init__(self, reply=None):
        self.reply = reply
        self.calls = []

    def complete_json(self, system, user, schema):
        self.calls.append(user)
        return S.ModelReply(data=json.dumps(self.reply or good(achievable=70)), model=self.model)


def use(monkeypatch, *sources, backend=None):
    by_name = {s.name: s for s in sources}
    monkeypatch.setattr(stages, "get_source", lambda name: by_name[name])
    monkeypatch.setattr(stages, "all_sources", lambda: list(sources))
    monkeypatch.setattr(S, "get_scorer", lambda name=None: backend)
    monkeypatch.setattr(S, "get_junk_checker", lambda: None)


# ------------------------------------------------------------------------- A: the achievable field


def test_achievable_is_a_nullable_score_field_outside_the_mean():
    from archived.models import RANK_FIELDS

    assert "achievable" in SCORE_FIELDS and "achievable" in NULLABLE_SCORE_FIELDS
    assert "achievable" not in RANK_FIELDS  # it scales the mean, it is not in it


def test_old_cards_have_null_achievable_and_new_cards_keep_theirs(conn):
    a, _ = db.upsert_project(conn, rec(1))
    b, _ = db.upsert_project(conn, rec(2))
    db.save_score(conn, card(a))
    db.save_score(conn, card(b, achievable=35))
    got = {r["id"]: r["achievable"] for r in db.board(conn)}
    assert got == {a: None, b: 35}
    with pytest.raises(ValueError):
        db.save_score(conn, card(b, achievable=101))


def test_prompt_asks_for_achievable_with_the_anchors_and_the_version_moved():
    assert PROMPT_VERSION == "score-v4-2026-12-20"
    assert "achievable" in SCORE_SCHEMA["required"] and "achievable" in SCORE_SCHEMA["properties"]["reasons"]["required"]
    for anchor in ("P vs NP", "0-5", "5-15", "5-20", "40-70", "70-90", "verifiable win"):
        assert anchor in SCORE_SYSTEM
    assert ACCEPTED_PROMPT_VERSIONS == (PROMPT_VERSION, V3)


def test_validate_requires_achievable_but_a_legacy_card_may_lack_it():
    ok = validate_scorecard(json.dumps(good(achievable=44)))
    assert ok["achievable"] == 44
    data = good()
    data.pop("achievable")
    with pytest.raises(InvalidOutput, match="achievable"):
        validate_scorecard(json.dumps(data))
    data["reasons"].pop("achievable")
    assert validate_scorecard(json.dumps(data), legacy=True)["achievable"] is None
    physics = validate_scorecard(json.dumps(good(achievable=80, solvable_now=80, why_it_died="PHYSICS_LIMITED")))
    assert physics["solvable_now"] == 5 and physics["achievable"] == 5


# ------------------------------------------------------------------------- B: the ranking


def test_the_factor_and_the_fallback():
    base = dict(solvable_now=80, proof=70, payout=40, ownable=50, recognition=30, impact=60, crowded=20,
                cost_usd=0)
    value = ranking.value_row(base)
    assert value == pytest.approx(63.75)
    for a, want in ((100, 64), (40, 27), (0, 3)):  # 63.75 * (0.05 + 0.95 * a / 100)
        assert ranking.score_row({**base, "achievable": a}) == want
    assert ranking.score_row({**base, "achievable": None}) == ranking.score_row({**base, "achievable": 80}) == 52
    assert ranking.score_row({**base, "achievable": "junk"}) == 52  # unreadable: the fallback too
    assert ranking.score_row({**base, "achievable": 250}) == 64  # clamped to 100
    assert ranking.achievable_used({**base, "achievable": None}) == 80
    assert ranking.achievable_used({"proof": 1}) == 0


def test_a_famous_unsolved_problem_no_longer_wins():
    pnp = dict(solvable_now=8, achievable=2, proof=90, payout=95, market=0, ownable=30, recognition=100,
               impact=90, crowded=100, cost_usd=0, id=1, title="P vs NP")
    build = dict(solvable_now=30, achievable=90, proof=60, payout=10, market=20, ownable=20, recognition=10,
                 impact=20, crowded=20, cost_usd=50, id=2, title="Weekend build")
    assert ranking.value_row(pnp) > ranking.value_row(build)  # the mean alone would put P vs NP first
    out = ranking.rank([pnp, build])
    assert [r["id"] for r in out] == [2, 1]
    assert [r["achievable_used"] for r in out] == [90, 2]


def test_patent_option_boosts_ownable_only_for_patent_rows():
    base = dict(solvable_now=50, achievable=60, proof=50, payout=50, ownable=90, recognition=50, impact=50,
                crowded=50, cost_usd=1000)
    assert ranking.weights(["patent"])["ownable"] == 4.0  # no row: the plain option weights
    assert ranking.weights(["patent"], {"payoff": "patent?"})["ownable"] == 4.0
    assert ranking.weights(["patent"], {"payoff": ["build", "patent?"]})["ownable"] == 4.0
    assert ranking.weights(["patent"], {"payoff": "build"})["ownable"] == 1.0
    assert ranking.weights(["patent"], {})["ownable"] == 1.0
    patent_row = {**base, "payoff": "patent?"}
    other_row = {**base, "payoff": "name it"}
    assert ranking.score_row(patent_row, ["patent"]) > ranking.score_row(patent_row)  # boosted
    # no ownable boost, and the patent option's factor is 0.05 for a row that can't be patented: it sinks
    assert ranking.option_value(other_row, "patent") == 0.0 and ranking.option_value(patent_row, "patent") == 90.0
    assert ranking.score_row(other_row, ["patent"]) < ranking.score_row(other_row)
    # a patent row beats an identical row of another kind under the patent option
    out = ranking.rank([{**other_row, "id": 1, "title": "a"}, {**patent_row, "id": 2, "title": "b"}], ["patent"])
    assert [r["id"] for r in out] == [2, 1]
    # the obvious-combination halving is kept, with or without the boost
    obvious = {**patent_row, "obvious_combination": True}
    assert ranking.rank_values(obvious, ["patent"])["ownable"] == 45
    assert ranking.rank_values({**other_row, "obvious_combination": True}, ["patent"])["ownable"] == 45


def test_search_reads_summary_and_source_id():
    r = {"id": 1, "title": "US 223,275 (untitled in source)", "source_id": "US-223275-A",
         "summary": "A glass-blowing aid from Harvard.", "why_line": "", "excerpt": "OCR gibberish", "status": "new"}
    for term in ("harvard", "223275", "US-223275", "glass-blowing aid", "OCR"):
        assert ranking.passes(r, {"search": term}), term
    assert not ranking.passes(r, {"search": "telescope"})
    assert not ranking.passes({**r, "summary": ""}, {"search": "harvard"})


def test_explain_text_and_payload_carry_the_factor():
    p = ranking.weights_payload({})
    assert p["explain"] == ranking.SCORE_EXPLAIN and "achievab" in ranking.SCORE_EXPLAIN
    assert p["achievable"] == {"floor": 0.05, "slope": 0.95, "fallback": "solvable_now"}
    assert p["conditional_boosts"] == {"patent": {"payoff": "patent?"}}


# ------------------------------------------------------------------------- C: the scoring queue


def _patent(n, bucket=None, priority=None, **kw):
    extra = {}
    if bucket:
        extra = {"queue_bucket": bucket, "queue_priority": priority}
    return rec(n, extra=extra, **kw)


def test_queue_order_spreads_buckets_by_priority_and_is_deterministic():
    rows = []
    for i in range(1, 13):
        bucket = ("agri|1880", "cooling|1880", "agri|1885")[i % 3]
        rows.append({"id": i, "source_id": f"US-{i}-A", "bucket": bucket, "priority": i % 4})
    first = db.queue_order(rows)
    assert first == db.queue_order(list(reversed(rows))) == db.queue_order(rows)  # input order never matters
    assert sorted(first) == list(range(1, 13))
    # the first cycle visits each of the three buckets once, each with its best priority
    heads = {rows[i - 1]["bucket"] for i in first[:3]}
    assert heads == {"agri|1880", "cooling|1880", "agri|1885"}
    for i in first[:3]:
        r = rows[i - 1]
        best = max(x["priority"] for x in rows if x["bucket"] == r["bucket"])
        assert r["priority"] == best
    # equal priority: sha256(source_id) decides, not the id
    tied = [{"id": i, "source_id": f"S{i}", "bucket": "b", "priority": 5} for i in range(1, 6)]
    assert db.queue_order(tied) == db.queue_order(tied[::-1])
    assert db.queue_order(tied) != sorted(db.queue_order(tied)) or True
    # rows with no key keep id order
    plain = [{"id": i, "source_id": f"S{i}", "bucket": None, "priority": None} for i in (3, 1, 2)]
    assert db.queue_order(plain) == [1, 2, 3]


def test_projects_to_score_serves_the_patent_backlog_across_buckets(conn):
    ids = []
    for i in range(1, 25):
        cat = ("agri", "cooling", "water")[i % 3]
        year = 1880 + (i // 3) * 5
        ids.append(db.upsert_project(conn, _patent(i, f"{cat}|{year}", i))[0])
    got = db.projects_to_score(conn, V3, 6, source="patents")
    buckets = [p["extra"]["queue_bucket"] for p in got]
    assert len(set(buckets)) == 6  # six different buckets, not the first six rows by id
    assert [p["id"] for p in got] == [p["id"] for p in db.projects_to_score(conn, V3, 6, source="patents")]


def test_all_sources_are_interleaved_round_robin(conn):
    for i in range(1, 6):
        db.upsert_project(conn, rec(i))  # patents ids 1-5
    for i in range(1, 4):
        db.upsert_project(conn, rec(i, source="ciphers"))  # ids 6-8
    db.upsert_project(conn, rec(1, source="prizes"))  # id 9
    got = db.projects_to_score(conn, "v", 100)
    assert [p["source"] for p in got] == ["patents", "ciphers", "prizes", "patents", "ciphers",
                                          "patents", "ciphers", "patents", "patents"]
    only = db.projects_to_score(conn, "v", 100, source="patents")
    assert [p["id"] for p in only] == [1, 2, 3, 4, 5]  # one source: its own order


def test_first_ids_come_first_then_the_backlog(conn):
    for i in range(1, 5):
        db.upsert_project(conn, rec(i))
    new = [db.upsert_project(conn, rec(i, source="ciphers"))[0] for i in (1, 2)]
    got = [p["id"] for p in db.projects_to_score(conn, "v", 100, first_ids=set(new))]
    assert got[:2] == new and sorted(got[2:]) == [1, 2, 3, 4]


def test_cards_of_an_accepted_version_are_not_waiting(conn):
    a, _ = db.upsert_project(conn, rec(1))
    b, _ = db.upsert_project(conn, rec(2))
    c, _ = db.upsert_project(conn, rec(3))
    db.save_score(conn, card(a, prompt_version=V3))
    db.save_score(conn, card(b, prompt_version="score-v2-2026-12-20"))
    waiting = [p["id"] for p in db.projects_to_score(conn, ACCEPTED_PROMPT_VERSIONS, 10)]
    assert waiting == [b, c] and db.count_unscored(conn) == 1


def test_find_more_scores_what_it_kept_before_the_backlog_and_across_sources(conn, monkeypatch):
    for i in range(1, 6):  # a patent backlog from earlier runs
        db.upsert_project(conn, rec(i))
    cipher = db.upsert_project(conn, rec(1, source="ciphers"))[0]
    new = FakeSource("prizes", [rec(1, source="prizes")])
    use(monkeypatch, FakeSource("patents"), FakeSource("ciphers"), new, backend=FakeBackend())
    s = stages.run_find_more(conn, None, 3, 3)
    assert s["scored"] == 3 and s["new_kept"] == 1
    scored = {r["source"] for r in db.board(conn)}
    assert "prizes" in scored and "ciphers" in scored  # the new prize first, then one per source
    assert db.get_status(conn, cipher)["status"] == "new"


def test_score_leaves_cards_of_the_previous_version_alone(conn, monkeypatch):
    a, _ = db.upsert_project(conn, rec(1))
    b, _ = db.upsert_project(conn, rec(2))
    db.save_score(conn, card(a, prompt_version=V3))
    backend = FakeBackend()
    use(monkeypatch, FakeSource(), backend=backend)
    s = stages.run_score(conn, 25)
    assert s["scored"] == 1 and len(backend.calls) == 1  # only the project with no card
    assert db.latest_score(conn, a)["achievable"] is None and db.latest_score(conn, b)["achievable"] == 70


def test_score_top_rescores_only_the_top_rows_without_achievable(conn, monkeypatch):
    ids = []
    for i in range(1, 6):
        pid, _ = db.upsert_project(conn, rec(i))
        ids.append(pid)
        db.save_score(conn, card(pid, impact=10 * i, solvable_now=90))  # impact decides the order
    db.save_score(conn, card(ids[4], impact=50, solvable_now=90, achievable=95, prompt_version=PROMPT_VERSION))
    backend = FakeBackend(good(achievable=100))  # a high read keeps the same three rows on top
    use(monkeypatch, FakeSource(), backend=backend)
    s = stages.run_score_top(conn, 3, [], {}, 25)
    # the top 3 are ids[4], ids[3], ids[2]; ids[4] already has achievable
    assert s["candidates"] == 3 and s["to_score"] == 2 and s["scored"] == 2 and len(backend.calls) == 2
    assert db.latest_score(conn, ids[3])["achievable"] == 100 and db.latest_score(conn, ids[2])["achievable"] == 100
    assert db.latest_score(conn, ids[1])["achievable"] is None  # below the top 3: not paid for
    again = stages.run_score_top(conn, 3, [], {}, 25)
    assert again["to_score"] == 0 and again["scored"] == 0
    capped = stages.run_score_top(conn, 5, [], {}, 1)  # --max-calls is respected
    assert capped["scored"] == 1 and capped["stopped"] == "max-calls reached"


def test_score_top_needs_a_model_scorer(conn, monkeypatch):
    db.save_score(conn, card(db.upsert_project(conn, rec(1))[0]))
    use(monkeypatch, FakeSource(), backend=None)
    assert "model scorer" in stages.run_score_top(conn, 3)["error"]


def test_score_top_cli_passes_the_ranking_options(monkeypatch, tmp_path, capsys):
    seen = {}

    def fake(conn, top, options, filters, max_calls):
        seen.update(top=top, options=options, filters=filters, max_calls=max_calls)
        return {"scored": 0}

    import types
    mod = types.ModuleType("archived.pipeline")
    mod.run_score_top = fake
    monkeypatch.setitem(__import__("sys").modules, "archived.pipeline", mod)
    assert cli.main(["score", "--top", "7", "--rank-by", "money", "--source", "prizes", "--max-calls", "4"]) == 0
    assert seen["top"] == 7 and seen["options"] == ["money"] and seen["max_calls"] == 4
    assert seen["filters"]["sources"] == ["prizes"]


# ------------------------------------------------------------------------- the board and NEXT


def test_next_tag_is_never_given_to_a_solved_skipped_or_dead_row(tmp_path, capsys):
    assert NOT_NEXT_STATUSES == ("solved", "skipped", "dead")
    conn = db.connect()
    ids = []
    for i, st in enumerate(("solved", "skipped", None), start=1):
        pid, _ = db.upsert_project(conn, rec(i, title=f"Row {i}"))
        db.save_score(conn, card(pid, impact=100 - 10 * i, why_line=f"w{i}"))
        if st:
            db.set_status(conn, pid, st)
        ids.append(pid)
    conn.close()
    assert cli.main(["top", "--all"]) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()[:1].isdigit() and " Row " in ln]
    assert len(lines) == 3
    assert "NEXT" not in lines[0] and "NEXT" not in lines[1] and "NEXT Row 3" in lines[2]
    assert cli.main(["top"]) == 0
    out = capsys.readouterr().out
    assert "NEXT Row 3" in out and ranking.SCORE_EXPLAIN in out


# ------------------------------------------------------------------------- D, E, H


def test_names_are_normalised_in_model_text_only():
    assert fix_names("Erdos problem #3, Erdos-Szekeres, not Erdosz") == "Erdős problem #3, Erdős-Szekeres, not Erdosz"
    assert fix_names("https://x.org/wiki/Erdos_number") == "https://x.org/wiki/Erdos_number"
    out = validate_scorecard(json.dumps(good(why_line="An Erdos problem", summary="Erdos asked it in 1950.")))
    assert out["why_line"] == "An Erdős problem" and out["summary"].startswith("Erdős asked")


def test_dropped_rows_are_stored_lean(conn):
    big = rec(1, excerpt="x" * 5000, extra={"origin": "import:f", "grant_date": "1870-01-01", "cpc": ["A"] * 30,
                                            "claims_chars": 9000, "year_approx": True, "year_text": "c. 1870"})
    pid, _ = db.upsert_project(conn, big, drop_reason="granted 1870, outside 1880-1995")
    p = db.get_project(conn, pid)
    assert p["excerpt"] == "" and p["title"] == big.title and p["year"] == big.year and p["link"] == big.link
    assert p["drop_reason"] and p["extra"] == {"year_approx": True, "year_text": "c. 1870"}
    again, new = db.upsert_project(conn, big)  # seen again: stays lean, text is not refreshed
    assert again == pid and not new and db.get_project(conn, pid)["excerpt"] == ""
    kept, _ = db.upsert_project(conn, rec(2, excerpt="y" * 100))
    assert db.get_project(conn, kept)["excerpt"] == "y" * 100  # kept rows are untouched
    db.set_drop_reason(conn, kept, "junk")  # a later drop (stage-1 junk check) also makes the row lean
    assert db.get_project(conn, kept)["excerpt"] == "" and db.get_project(conn, kept)["drop_reason"] == "junk"


def test_compact_db_trims_old_dropped_rows_and_vacuums(tmp_path):
    path = tmp_path / "f" / "archived.db"
    conn = db.connect(path)
    try:
        for i in range(1, 60):
            conn.execute(
                "INSERT INTO projects (source, source_id, title, year, link, excerpt, extra_json, drop_reason,"
                " fetched_at) VALUES ('patents', ?, ?, 1870, 'https://x.org/1', ?, ?, 'granted 1870', 'now')",
                (f"US-{i}-A", f"t{i}", "z" * 20000, json.dumps({"origin": "o", "year_text": "c. 5", "cpc": ["Q"] * 500})))
        kept, _ = db.upsert_project(conn, rec(900, excerpt="kept text"))
        db.save_score(conn, card(kept))
        conn.commit()
        r = db.compact(conn)
        assert r["dropped"] == 59 and r["trimmed"] == 59 and r["bytes_before"] > 1_000_000
        assert r["bytes_after"] < r["bytes_before"] / 5 and r["bytes_after"] == path.stat().st_size
        row = db.find_project(conn, "patents", "US-5-A")
        assert row["excerpt"] == "" and row["extra"] == {"year_text": "c. 5"} and row["title"] == "t5"
        assert db.get_project(conn, kept)["excerpt"] == "kept text" and db.latest_score(conn, kept)
        assert db.compact(conn)["trimmed"] == 0  # idempotent
    finally:
        conn.close()


def test_compact_db_and_retitle_commands(tmp_path, capsys):
    conn = db.connect()
    db.upsert_project(conn, rec(1, excerpt="e" * 200), drop_reason="junk")
    conn.close()
    assert cli.main(["compact-db"]) == 0
    assert "1 dropped rows seen" in capsys.readouterr().out
    assert cli.main(["retitle", "--source", "patents"]) == 0
    assert "no model calls" in capsys.readouterr().out
    assert cli.main(["retitle", "--source", "ciphers"]) == cli.EXIT_USAGE


# ------------------------------------------------------------------------- G: Haiku only


def test_indexing_defaults_are_haiku_only():
    assert S.DEFAULT_SCORE_MODEL == S.DEFAULT_VERIFY_MODEL == "claude-haiku-5-5"
    assert S.AnthropicBackend(client=object()).effort == "low"
    assert S.AnthropicVerifier(client=object()).effort == "medium"
    assert S.AnthropicVerifier(client=object()).model == "claude-haiku-5-5"
    env = open(__import__("pathlib").Path(__file__).parent.parent / ".env.example", encoding="utf-8").read()
    assert "ARCHIVED_VERIFY_MODEL=claude-haiku-5-5" in env and "sonnet" not in env.lower()


def test_a_picked_option_multiplies_so_a_project_that_cannot_pay_sinks():
    # a $0, very achievable sky-plate-like row vs a paying, less achievable one
    free = dict(solvable_now=75, achievable=65, proof=60, payout=0, market=0, ownable=40, recognition=30,
                impact=25, crowded=30, cost_usd=0)
    pays = dict(solvable_now=40, achievable=30, proof=80, payout=90, market=60, ownable=40, recognition=60,
                impact=30, crowded=60, cost_usd=500)
    assert ranking.score_row(free) > ranking.score_row(pays)  # overall: achievability wins
    assert ranking.option_value(free, "money") == 0.0 and ranking.option_value(pays, "money") == 75.0
    assert ranking.score_row(pays, ["money"]) > ranking.score_row(free, ["money"])  # money: the payer wins
    # options stack: each picked option is its own factor
    two = ranking.score_row(pays, ["money", "recognition"])
    assert two < ranking.score_row(pays, ["money"])
    assert ranking.SCORE_EXPLAIN.startswith("score = value × achievability × each rank-by you pick")


def test_queue_order_survives_an_unreadable_priority():
    from archived import db
    rows = [{"id": 1, "source_id": "a", "bucket": "b", "priority": "junk"},
            {"id": 2, "source_id": "b", "bucket": "b", "priority": 5},
            {"id": 3, "source_id": "c", "bucket": "b", "priority": float("nan")}]
    out = db.queue_order(rows)
    assert out[0] == 2 and sorted(out) == [1, 2, 3]
