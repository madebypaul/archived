"""server.py + web/index.html: API, local-only guard, background find-more jobs, and
the JS ranker's parity with ranking.py. No network: everything runs against a temp
findings dir; node / Playwright tests skip when those tools are missing.

All rows here are FAKE test fixtures (FAKE-n ids, example.org links); none is a real record.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archived import db, ranking, server
from archived.models import (
    BASE_WEIGHTS,
    DIFFICULTY,
    RANK_BOOSTS,
    RANK_FIELDS,
    RANK_OPTIONS,
    SOURCE_LABELS,
    SOURCES,
    RawRecord,
    ScoreCard,
)
from archived.sources.base import SourceUnavailable

BASE = "http://127.0.0.1:8787"
INDEX = Path(server.__file__).resolve().parent / "web" / "index.html"


# ----------------------------------------------------------------------------- fixtures


@pytest.fixture
def findings(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(tmp_path / "findings"))
    monkeypatch.chdir(tmp_path)
    return tmp_path / "findings"


def add_row(conn, i: int, *, source: str = "patents", title: str | None = None, year: int | None = 1930,
            cost: int | None = 140, category: str | None = None, excerpt: str = "fake excerpt",
            why: str = "fake why line", evidence: dict | None = None, **scores) -> int:
    rec = RawRecord(source=source, source_id=f"FAKE-{i}", title=title or f"Fake row {i}", year=year,
                    link=f"https://example.org/fake/{i}", excerpt=excerpt,
                    category=category if category is not None else ("cooling" if source == "patents" else None))
    pid, _ = db.upsert_project(conn, rec)
    subs = {"solvable_now": 50, "proof": 50, "payout": 50, "ownable": 50, "recognition": 50,
            "impact": 50, "crowded": 50}
    obvious = scores.pop("obvious_combination", False)
    difficulty = scores.pop("difficulty", "easy")
    payoff = scores.pop("payoff", "build")
    subs.update(scores)
    db.save_score(conn, ScoreCard(
        project_id=pid, cost_usd=cost, difficulty=difficulty, payoff=payoff, why_it_died="MISSING_ENABLER",
        what_changed="fake: cheap sensors", why_line=why, first_test="fake: bench test",
        physics_risk="fake: none", obvious_combination=obvious, evidence=evidence or {"note": "fake"},
        model="test", prompt_version="test-1", stage="llm", **subs))
    return pid


@pytest.fixture
def seeded(findings):
    conn = db.connect()
    ids = {
        "top": add_row(conn, 1, title="Fake evaporative cooler", solvable_now=90, proof=80, cost=90),
        "cipher": add_row(conn, 2, source="ciphers", title="Fake field message", year=1944, cost=0, payoff="name it"),
        "plate": add_row(conn, 3, source="skyplates", title="Fake plate", year=None, cost=None),
        "skip": add_row(conn, 4, title="Fake skipped", solvable_now=99),
    }
    db.set_status(conn, ids["skip"], "skipped")
    # a dropped record: stays in the DB, never on the board
    db.upsert_project(conn, RawRecord(source="patents", source_id="FAKE-99", title="Fake junk",
                                      year=1920, link="https://example.org/fake/99"), drop_reason="physics gate")
    conn.close()
    return ids


@pytest.fixture
def client(findings):
    app = server.create_app()
    with TestClient(app, base_url=BASE) as c:
        c.app_state = app.state
        yield c


def fake_pipeline(monkeypatch, fn) -> None:
    mod = types.ModuleType("archived.pipeline")
    mod.run_find_more = fn
    monkeypatch.setitem(sys.modules, "archived.pipeline", mod)


def wait_job(client, job_id: str, timeout: float = 10.0) -> dict:
    client.app_state.jobs.join(job_id, timeout)
    deadline = time.monotonic() + timeout
    while True:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running") or time.monotonic() > deadline:
            return job
        time.sleep(0.02)


def page_html() -> str:
    return INDEX.read_text(encoding="utf-8")


def block(html: str, ident: str) -> str:
    m = re.search(rf'<script[^>]*id="{ident}"[^>]*>(.*?)</script>', html, re.S)
    assert m, ident
    return m.group(1)


# ----------------------------------------------------------------------------- page + guards


def test_index_is_served_with_a_strict_csp(client):
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "archived_" in r.text
    csp = r.headers["content-security-policy"]
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert "default-src 'none'" in csp and "connect-src 'self'" in csp
    # one hash per inline block: 3 scripts (cases JSON, ranker, app) + 1 style
    assert len(re.findall(r"'sha256-", csp.split("style-src")[0])) == 3
    assert len(re.findall(r"'sha256-", csp.split("style-src")[1])) == 1
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_page_is_self_contained_and_never_parses_api_data_as_html():
    html = page_html()
    app = block(html, "app") + block(html, "ranker")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert bad not in app, bad
    assert not re.search(r"<script[^>]+src=", html)
    assert not re.search(r"<link[^>]+stylesheet", html)
    assert "@import" not in html and "url(" not in html
    assert html.count("fetch(") == 1  # the api() wrapper; every call below passes a same-origin path
    for call in re.findall(r'\b(?:api|post)\((["\'])(.*?)\1', app):
        assert call[1].startswith("/api/"), call
    assert "archived_" in html and "NEXT" in html and "FIND MORE (next 100)" in html
    for col in ("#", "SCORE", "PROJECT", "YEAR", "SOURCE", "LEVEL", "WHY", "COST", "PAYOFF"):
        assert f"<span>{col}</span>" in html


def test_requests_for_other_hosts_are_refused(findings):
    app = server.create_app()
    with TestClient(app, base_url="http://evil.example") as c:
        r = c.get("/api/board")
        assert r.status_code == 403 and "127.0.0.1" in r.json()["detail"]
    with TestClient(app, base_url="http://localhost:8787") as c:
        assert c.get("/api/counts").status_code == 200


def test_api_refuses_cross_site_browser_requests(client, seeded):
    assert client.get("/api/board", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/brief/1", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert client.get("/api/board", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert client.get("/api/board", headers={"Sec-Fetch-Site": "none"}).status_code == 200  # typed URL
    assert client.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200  # the page itself


def test_posts_must_be_same_origin_json(client, seeded):
    body = {"id": seeded["top"], "status": "starred"}
    r = client.post("/api/status", json=body, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/status", content=json.dumps(body), headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    r = client.post("/api/status", json=body, headers={"Origin": BASE})
    assert r.status_code == 200


# ----------------------------------------------------------------------------- board / weights / counts


def test_board_rows_hidden_and_dropped(client, seeded):
    rows = client.get("/api/board").json()
    assert {r["id"] for r in rows} == {seeded["top"], seeded["cipher"], seeded["plate"]}
    rows_all = client.get("/api/board?include_hidden=1").json()
    assert {r["id"] for r in rows_all} == set(seeded.values())
    top = next(r for r in rows if r["id"] == seeded["top"])
    for key in db.BOARD_KEYS:
        assert key in top
    assert top["source_label"] == "PATENT" and top["link"] == "https://example.org/fake/1"
    # the exact Python cheapness rides along so the browser ranks with the same float
    for r in rows_all:
        assert r["cheapness"] == ranking.cheapness(r["cost_usd"])


def test_board_rows_carry_market_and_summary(client, findings):
    conn = db.connect()
    new = add_row(conn, 1, market=70, summary="A fake plain summary. It reads easily.")
    old = add_row(conn, 2)  # a card made without market / summary (as old cards are)
    conn.close()
    rows = {r["id"]: r for r in client.get("/api/board").json()}
    assert rows[new]["market"] == 70 and rows[new]["summary"] == "A fake plain summary. It reads easily."
    assert rows[old]["market"] is None and rows[old]["summary"] == ""


def test_board_budget_bounds(client, findings):
    conn = db.connect()
    ids = {c: add_row(conn, i, cost=c) for i, c in enumerate([0, 90, 100, 500, 1000, 1001, None], start=1)}
    conn.close()

    def got(query: str) -> list:
        res = client.get("/api/board" + query)
        assert res.status_code == 200, res.text
        return sorted((r["cost_usd"] for r in res.json()), key=lambda c: (c is None, c or 0))

    assert got("") == [0, 90, 100, 500, 1000, 1001, None]  # no bound: unknown cost kept
    assert got("?budget_min=&budget_max=") == [0, 90, 100, 500, 1000, 1001, None]
    assert got("?budget_max=500") == [0, 90, 100, 500]  # inclusive, unknown cost dropped
    assert got("?budget_min=100&budget_max=1000") == [100, 500, 1000]
    assert got("?budget_min=1000&budget_max=100") == [100, 500, 1000]  # swapped
    assert got("?budget_min=0") == [0, 90, 100, 500, 1000, 1001]
    assert got("?budget_max=%241%2C000") == [0, 90, 100, 500, 1000]  # "$1,000"
    rows = client.get("/api/board?budget_max=500").json()
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)  # still id order: the page ranks
    assert all(r["cheapness"] == ranking.cheapness(r["cost_usd"]) for r in rows)
    assert ids[None] not in {r["id"] for r in rows}
    for bad in ("?budget_min=-1", "?budget_max=abc", "?budget_max=1k", "?budget_max=nan"):
        res = client.get("/api/board" + bad)
        assert res.status_code == 422 and "budget_m" in res.json()["detail"], bad
    res = client.get("/api/board?budget=%3C1k")  # the old param is refused, not ignored
    assert res.status_code == 422 and "budget_min / budget_max" in res.json()["detail"]
    assert client.get("/api/board?budget=any").status_code == 200


def test_empty_board(client):
    assert client.get("/api/board").json() == []
    assert client.get("/api/counts").json() == {"scanned": 0, "dropped": 0, "scored": 0, "ranked": 0, "unscored": 0}


def test_counts(client, seeded):
    assert client.get("/api/counts").json() == {"scanned": 5, "dropped": 1, "scored": 4, "ranked": 3, "unscored": 0}


def test_weights_serve_the_models_constants(client, seeded):
    w = client.get("/api/weights").json()
    assert w["base"] == BASE_WEIGHTS
    assert w["boosts"] == RANK_BOOSTS
    assert w["rank_fields"] == list(RANK_FIELDS)
    assert w["options"] == list(RANK_OPTIONS)
    assert w["difficulty"] == list(DIFFICULTY)
    assert w["sources"] == list(SOURCES)
    assert w["source_labels"] == SOURCE_LABELS
    assert w["hidden_statuses"] == ["skipped", "dead"]
    assert "budget_limit_usd" not in w  # budget is budget_min / budget_max now, no fixed limit
    assert "market" in w["rank_fields"] and w["base"]["market"] == 1.0
    assert w["boosts"]["money"] == {"payout": 3.0, "market": 3.0}
    assert w["cheapness"]["unknown"] == ranking.UNKNOWN_COST_CHEAPNESS
    # categories stored in the DB show up even when the source module is not installed
    assert "cooling" in w["categories"]["patents"]


# ----------------------------------------------------------------------------- status


def test_status_roundtrip_and_hiding(client, seeded):
    pid = seeded["top"]
    r = client.post("/api/status", json={"id": pid, "status": "solved", "note": "fake private note"})
    assert r.status_code == 200
    assert r.json() == {"id": pid, "status": "solved", "note": "fake private note", "starred": False}
    r = client.post("/api/status", json={"id": pid, "status": "working"})  # note kept
    assert r.json()["note"] == "fake private note"
    r = client.post("/api/status", json={"id": pid, "status": "working", "note": ""})  # "" clears
    assert r.json()["note"] is None
    client.post("/api/status", json={"id": pid, "status": "dead"})
    assert pid not in {row["id"] for row in client.get("/api/board").json()}
    assert client.get("/api/counts").json()["ranked"] == 2
    client.post("/api/status", json={"id": pid, "status": "new"})
    assert pid in {row["id"] for row in client.get("/api/board").json()}


def test_status_starred_is_an_alias_for_the_star(client, seeded):
    pid = seeded["top"]
    client.post("/api/status", json={"id": pid, "status": "working", "note": "fake note"})
    r = client.post("/api/status", json={"id": pid, "status": "starred"})  # stars it, the status stays
    assert r.status_code == 200
    assert r.json() == {"id": pid, "status": "working", "note": "fake note", "starred": True}
    row = next(x for x in client.get("/api/board").json() if x["id"] == pid)
    assert row["status"] == "working" and row["starred"] is True


def test_star_api(client, seeded):
    pid = seeded["cipher"]
    client.post("/api/status", json={"id": pid, "status": "working", "note": "fake note"})
    r = client.post("/api/star", json={"id": pid, "starred": True})
    assert r.status_code == 200
    assert r.json() == {"id": pid, "status": "working", "note": "fake note", "starred": True}
    r = client.post("/api/star", json={"id": seeded["plate"], "starred": True})  # no status row yet
    assert r.json() == {"id": seeded["plate"], "status": "new", "note": None, "starred": True}
    rows = {x["id"]: x for x in client.get("/api/board").json()}
    assert rows[pid]["starred"] is True and rows[seeded["top"]]["starred"] is False
    r = client.post("/api/status", json={"id": pid, "status": "solved"})  # a status change keeps the star
    assert r.json() == {"id": pid, "status": "solved", "note": "fake note", "starred": True}
    r = client.post("/api/star", json={"id": pid, "starred": False})
    assert r.json() == {"id": pid, "status": "solved", "note": "fake note", "starred": False}
    assert client.post("/api/star", json={"id": 424242, "starred": True}).status_code == 404
    for bad in ({"id": pid}, {"starred": True}, {"id": 0, "starred": True}, {"id": pid, "starred": "yes"},
                {"id": pid, "starred": 1}, {"id": pid, "starred": None}):
        assert client.post("/api/star", json=bad).status_code == 422, bad
    body = {"id": pid, "starred": True}
    assert client.post("/api/star", json=body, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/api/star", content=json.dumps(body), headers={"Content-Type": "text/plain"}).status_code == 415


def test_board_starred_only(client, seeded):
    client.post("/api/star", json={"id": seeded["top"], "starred": True})
    client.post("/api/star", json={"id": seeded["skip"], "starred": True})  # skipped AND starred
    ids = lambda q: {r["id"] for r in client.get("/api/board" + q).json()}  # noqa: E731
    assert ids("") == {seeded["top"], seeded["cipher"], seeded["plate"]}
    assert ids("?starred_only=1") == {seeded["top"]}
    assert ids("?starred_only=true&include_hidden=1") == {seeded["top"], seeded["skip"]}
    assert ids("?starred_only=0") == ids("")
    assert ids("?starred_only=1&budget_max=50") == set()  # the top row costs $90
    assert client.get("/api/board?starred_only=maybe").status_code == 422


def test_status_rejects_bad_input(client, seeded):
    r = client.post("/api/status", json={"id": seeded["top"], "status": "famous"})
    assert r.status_code == 422 and "starred" in r.json()["detail"]  # the error names the alias
    assert client.post("/api/status", json={"id": 424242, "status": "starred"}).status_code == 404
    assert client.post("/api/status", json={"status": "starred"}).status_code == 422
    assert client.post("/api/status", json={"id": seeded["top"], "status": "new", "note": "x" * 10_001}).status_code == 422


# ----------------------------------------------------------------------------- brief + export


def test_brief_is_written_and_returned(client, seeded, findings):
    pid = seeded["top"]
    r = client.get(f"/api/brief/{pid}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert "Fake evaporative cooler" in r.text
    files = list((findings / "briefs").glob(f"{pid}-*.md"))
    assert len(files) == 1 and files[0].read_text(encoding="utf-8") == r.text
    j = client.get(f"/api/brief/{pid}?format=json").json()
    assert j["id"] == pid and j["filename"] == files[0].name and j["markdown"] == r.text
    assert j["path"] == f"findings/briefs/{files[0].name}"
    assert client.get("/api/brief/424242").status_code == 404
    assert client.get(f"/api/brief/{pid}?format=html").status_code == 422


def test_export_starred(client, seeded, findings):
    client.post("/api/star", json={"id": seeded["cipher"], "starred": True})
    client.post("/api/status", json={"id": seeded["cipher"], "status": "working"})
    r = client.post("/api/export-starred", json={})
    assert r.status_code == 200 and r.json() == {"path": "findings/starred.md", "count": 1}
    md = (findings / "starred.md").read_text(encoding="utf-8")
    assert "Fake field message" in md and "my status working" in md


# ----------------------------------------------------------------------------- find-more jobs


def test_find_more_without_pipeline_is_a_clear_503(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "archived.pipeline", None)  # import fails like a missing module
    r = client.post("/api/find-more", json={})
    assert r.status_code == 503
    assert "archived.pipeline is not built yet" in r.json()["detail"]


def test_pipeline_missing_dependency_is_named(tmp_path, monkeypatch):
    (tmp_path / "fake_pipe_needs_dep.py").write_text("import surely_not_installed_pkg_xyz\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(server.PipelineMissing, match="surely_not_installed_pkg_xyz"):
        server.load_pipeline_fn("run_find_more", "fake_pipe_needs_dep")
    (tmp_path / "fake_pipe_no_fn.py").write_text("x = 1\n")
    with pytest.raises(server.PipelineMissing, match="no run_find_more"):
        server.load_pipeline_fn("run_find_more", "fake_pipe_no_fn")


def test_find_more_runs_in_background_with_progress(client, seeded, monkeypatch):
    calls = []

    def run_find_more(conn, source, limit, max_calls, *, progress=None):
        calls.append((source, limit, max_calls, threading.current_thread().name))
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 5  # its own connection works
        progress({"fetched": 3, "new": 2, "calls_used": 1, "max_calls": max_calls})
        return {"command": "find-more", "fetched": 3, "new": 2, "dropped": 1, "scored": 1,
                "calls_used": 1, "max_calls": max_calls, "path": Path("findings/x")}

    fake_pipeline(monkeypatch, run_find_more)
    r = client.post("/api/find-more", json={"source": "sky plates", "limit": 7, "max_calls": 3})
    assert r.status_code == 202
    job = r.json()
    assert job["status"] in ("queued", "running", "done") and job["params"] == {"source": "skyplates", "limit": 7, "max_calls": 3}
    done = wait_job(client, job["id"])
    assert done["status"] == "done", done
    assert done["result"]["scored"] == 1 and done["result"]["path"] == "findings/x"  # made JSON-safe
    assert done["progress"]["fetched"] == 3 and done["finished_at"]
    assert calls[0][:3] == ("skyplates", 7, 3) and calls[0][3].startswith("archived-job-")
    assert client.get("/api/jobs").json()[0]["id"] == job["id"]


def test_find_more_defaults_and_validation(client, monkeypatch):
    seen = []
    fake_pipeline(monkeypatch, lambda conn, source, limit, max_calls: seen.append((source, limit, max_calls)) or {})
    r = client.post("/api/find-more", json={})
    assert r.status_code == 202
    wait_job(client, r.json()["id"])
    assert seen == [(None, 100, 25)]  # pipeline without a progress kwarg still runs
    assert client.post("/api/find-more", json={"source": "comets"}).status_code == 422
    assert client.post("/api/find-more", json={"limit": 0}).status_code == 422
    assert client.post("/api/find-more", json={"limit": 5000}).status_code == 422
    assert client.post("/api/find-more", json={"max_calls": -1}).status_code == 422


def test_one_find_more_at_a_time(client, monkeypatch):
    release = threading.Event()

    def slow(conn, source, limit, max_calls, *, progress=None):
        release.wait(10)
        return {"scored": 0}

    fake_pipeline(monkeypatch, slow)
    first = client.post("/api/find-more", json={}).json()
    second = client.post("/api/find-more", json={})
    assert second.status_code == 409 and second.json()["job"]["id"] == first["id"]
    release.set()
    assert wait_job(client, first["id"])["status"] == "done"
    third = client.post("/api/find-more", json={})
    assert third.status_code == 202
    wait_job(client, third.json()["id"])


def test_find_more_errors_are_reported_on_the_job(client, monkeypatch):
    def unavailable(conn, source, limit, max_calls, *, progress=None):
        raise SourceUnavailable("set GOOGLE_APPLICATION_CREDENTIALS (fake test message)")

    fake_pipeline(monkeypatch, unavailable)
    job = wait_job(client, client.post("/api/find-more", json={}).json()["id"])
    assert job["status"] == "error" and job["error"].startswith("source unavailable: set GOOGLE")

    def broken(conn, source, limit, max_calls, *, progress=None):
        raise RuntimeError("boom")

    fake_pipeline(monkeypatch, broken)
    job = wait_job(client, client.post("/api/find-more", json={}).json()["id"])
    assert job["status"] == "error" and job["error"] == "RuntimeError: boom"
    assert client.get("/api/jobs/nope").status_code == 404


def test_score_job_scores_the_backlog(client, seeded, monkeypatch):
    calls = []

    def run_score(conn, max_calls, *, source=None, progress=None):
        calls.append((max_calls, source))
        progress({"scored": 1, "calls_used": 1, "max_calls": max_calls})
        return {"command": "score", "scored": 2, "unscored_left": 0, "calls_used": 2, "max_calls": max_calls}

    mod = types.ModuleType("archived.pipeline")
    mod.run_score = run_score
    monkeypatch.setitem(sys.modules, "archived.pipeline", mod)
    r = client.post("/api/score", json={"source": "sky plates"})
    assert r.status_code == 202 and r.json()["kind"] == "score"
    done = wait_job(client, r.json()["id"])
    assert done["status"] == "done" and done["result"]["scored"] == 2
    assert calls == [(25, "skyplates")]
    assert client.post("/api/score", json={"max_calls": -1}).status_code == 422
    assert client.post("/api/score", json={"source": "comets"}).status_code == 422
    mod.run_score = None
    r = client.post("/api/score", json={})
    assert r.status_code == 503 and "SCORE" in r.json()["detail"]


def test_counts_include_unscored_and_board_marks_approximate_years(client, findings):
    conn = db.connect()
    pid = add_row(conn, 1, source="ciphers", year=1700)
    conn.execute("UPDATE projects SET extra_json = ? WHERE id = ?",
                 (json.dumps({"year_approx": True, "year_text": "category: 18th-century inscriptions"}), pid))
    conn.commit()
    db.upsert_project(conn, RawRecord(source="patents", source_id="FAKE-2", title="Fake waiting", year=1930,
                                      link="https://example.org/fake/2"))
    conn.close()
    assert client.get("/api/counts").json()["unscored"] == 1
    row = client.get("/api/board").json()[0]
    assert row["year"] == 1700 and row["year_approx"] is True and "18th-century" in row["year_text"]
    html = page_html()
    assert "year_approx" in html and "yearTitle" in html


def test_serve_binds_localhost_only(monkeypatch):
    import uvicorn

    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    server.serve(9999)
    assert seen == {"host": "127.0.0.1", "port": 9999}


# ----------------------------------------------------------------------------- JS ranker parity


def rank_cases() -> dict:
    return json.loads(block(page_html(), "rank-cases"))


def test_page_self_check_cases_hold_in_ranking_py():
    """The fixed cases the page re-checks in JS at load are exactly what ranking.py computes."""
    cases = rank_cases()
    assert len(cases["score"]) >= 10 and len(cases["rank"]) >= 10
    for cost, want in cases["cheapness"]:
        assert ranking.cheapness(cost) == pytest.approx(want, abs=1e-9)
    for c in cases["score"]:
        assert ranking.score_row(c["row"], c["options"]) == c["expect"], c["name"]
    for c in cases["rank"]:
        got = [[r["id"], r["score"]] for r in ranking.rank(cases["rowsets"][c["rowset"]], c["options"], c["filters"])]
        assert got == c["expect"], c["name"]
    # market (incl. NULL) in overall and money; budget min/max (no bound, max, min+max, swapped)
    market_cases = [c for c in cases["score"] if "market" in c["row"]]
    assert any(c["row"]["market"] is None for c in market_cases)
    assert {"money"} <= {o for c in market_cases for o in c["options"]} and any(not c["options"] for c in market_cases)
    assert any(r.get("market") is None for r in cases["rowsets"]["market"])
    rank_filters = [c["filters"] for c in cases["rank"]]
    assert {"budget_min": None, "budget_max": None} in rank_filters and {"budget_max": 500} in rank_filters
    assert any(isinstance(f.get("budget_min"), int) and isinstance(f.get("budget_max"), int)
               and f["budget_min"] > f["budget_max"] for f in rank_filters)  # min > max: swapped
    assert any(f.get("budget_min") == 100 and f.get("budget_max") == 1000 for f in rank_filters)
    for f, want in cases["budget"]:
        nf = ranking.normalize_filters(f)
        assert [nf["budget_min"], nf["budget_max"]] == want, f
    assert len(cases["budget_bad"]) >= 8
    for f in cases["budget_bad"]:
        with pytest.raises(ValueError):
            ranking.normalize_filters(f)
    # starred_only: on, on + include_hidden, off, null; non-booleans are refused in both languages
    assert any(r.get("starred") is True for r in cases["rowsets"]["starred"])
    assert any("starred" not in r for r in cases["rowsets"]["starred"])  # an old row shape
    assert {"starred_only": True} in rank_filters and {"starred_only": False} in rank_filters
    assert any(f.get("starred_only") is True and f.get("include_hidden") for f in rank_filters)
    assert len(cases["starred_only_bad"]) >= 5
    for f in cases["starred_only_bad"]:
        with pytest.raises(ValueError, match="starred_only"):
            ranking.normalize_filters(f)
    # year text: BCE suffixes, leading minus, "..", "to", dashes; the page parses them like parse_years
    assert len(cases["years"]) >= 15 and len(cases["years_bad"]) >= 5
    for text, want in cases["years"]:
        assert list(ranking.parse_years(text)) == want, text
    for text in cases["years_bad"]:
        with pytest.raises(ValueError):
            ranking.parse_years(text)


NODE = shutil.which("node")

NODE_RUNNER = textwrap.dedent("""
    const vm = require("vm"), fs = require("fs");
    const [ranker, input] = process.argv.slice(2);
    const ctx = {}; vm.createContext(ctx);
    vm.runInContext(fs.readFileSync(ranker, "utf8"), ctx);
    const d = JSON.parse(fs.readFileSync(input, "utf8"));
    const R = ctx.Ranker.make(d.weights);
    const out = {
      selfcheck: ctx.Ranker.selfCheck(d.weights, d.cases),
      runs: d.runs.map(run => R.rank(d.rows, run.options, run.filters).map(r => [r.id, r.score, r.rank, r.achievable_used])),
      cheap: d.costs.map(c => R.cheapness(c)),
      fold: d.fold.map(s => ctx.Ranker.casefold(s)),
      years: d.years.map(s => { try { return R.normalizeFilters({years: s}).years; } catch (e) { return "error"; } }),
    };
    process.stdout.write(JSON.stringify(out));
""")


def random_rows(rng: random.Random, n: int) -> list[dict]:
    titles = ["Apple", "apple", "Äpfel", "straße", "STRASSE", "Ωmega", "zeta", "Cherokee ᏣᎳᎩ", "𝔉raktur", "fog mesh",
              "Night sky panel", "night  SKY", "ﬁeld message", "Ǆemal", "İstanbul plate"]
    rows = []
    for i in range(1, n + 1):
        cost = rng.choice([None, 0, 50, 100, 140, 300, 999, 1000, 1001, 2500, 9999, 10000, 25000,
                           rng.randint(0, 20000)])
        row = {"id": i, "source": rng.choice(SOURCES), "title": rng.choice(titles) + rng.choice(["", " ", f" {i % 4}"]),
               "year": rng.choice([None, 1850, 1899, 1900, 1930, 1950, 1951, rng.randint(1800, 1995)]),
               "category": rng.choice([None, "cooling", "Water", "storage"]),
               "why_line": rng.choice(["", "sim it", "Night sky", "prize still open"]),
               "excerpt": rng.choice(["", "short text", "FOG and sky"]),
               "cost_usd": cost, "difficulty": rng.choice(DIFFICULTY),
               "status": rng.choice(["new", "new", "new", "working", "working", "skipped", "dead", "solved"]),
               "obvious_combination": rng.random() < 0.3,
               "source_id": rng.choice(["US-223275-A", "enwiki:9", "DASCH-77", f"TEST-{i}"]),
               "summary": rng.choice(["", "Harvard plate of a variable star", "A glass-blowing aid", "night sky survey"]),
               "payoff": rng.choice(["build", "patent?", "prize", "sell", "name it", ["build", "patent?"], ["sell"], None])}
        for f in ("solvable_now", "proof", "payout", "ownable", "recognition", "impact", "crowded"):
            row[f] = rng.choice([0, 50, 100, rng.randint(0, 100), rng.randint(0, 100)])
        market = rng.choice([None, None, "absent", 0, 50, 100, rng.randint(0, 100), rng.randint(0, 100)])
        if market != "absent":  # None = an old card (unknown market); "absent" = no key at all
            row["market"] = market
        achievable = rng.choice([None, None, "absent", 0, 50, 100, 140, "40", "0x10", rng.randint(0, 100), rng.randint(0, 100)])
        if achievable != "absent":  # None = an old card (falls back to solvable_now); "absent" = no key at all
            row["achievable"] = achievable
        row["cheapness"] = ranking.cheapness(cost)  # as /api/board sends it
        rows.append(row)
    star_rng = random.Random(n)  # its own stream: rng's draws (and the runs drawn after) stay as they were
    for row in rows:
        starred = star_rng.choice([True, False, False, "absent"])
        if starred != "absent":  # "absent" = a row without the key (treated as not starred)
            row["starred"] = starred
    return rows


def random_runs(rng: random.Random, n: int) -> list[dict]:
    runs = [{"options": [], "filters": {}}]
    for _ in range(n):
        opts = [o for o in RANK_OPTIONS if rng.random() < 0.35]
        rng.shuffle(opts)
        f: dict = {}
        if rng.random() < 0.4:
            f["sources"] = rng.sample(list(SOURCES), rng.randint(1, 2))
        if rng.random() < 0.4:
            f["years"] = [rng.choice([None, 1850, 1900, 1930]), rng.choice([None, 1899, 1950, 1890])]
        if rng.random() < 0.3:
            f["difficulty"] = rng.sample(list(DIFFICULTY), rng.randint(1, 3))
        bounds = [None, 0, 50, 90, 100, 140, 500, 999, 1000, 1001, 5000, 20000, "1,000", " $250 ", ""]
        if rng.random() < 0.25:
            f["budget_min"] = rng.choice(bounds)
        if rng.random() < 0.25:
            f["budget_max"] = rng.choice(bounds)
        if rng.random() < 0.3:
            f["category"] = rng.choice(["cooling", "WATER", "storage"])
        if rng.random() < 0.3:
            f["search"] = rng.choice(["sky", "night  sky", "FOG", "strasse", "apple 2", "ﬁ", "harvard", "223275", "GLASS blowing", "dasch"])
        if rng.random() < 0.3:
            f["include_hidden"] = True
        runs.append({"options": opts, "filters": f})
    star_rng = random.Random(n)  # its own stream: rng's draws stay as they were
    for run in runs[1:]:
        pick = star_rng.random()
        if pick < 0.3:
            run["filters"]["starred_only"] = True
        elif pick < 0.4:
            run["filters"]["starred_only"] = star_rng.choice([False, None])
    return runs


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_js_ranker_matches_ranking_py_on_random_rows(tmp_path):
    rng = random.Random(20261220)
    rows = random_rows(rng, 160)
    runs = random_runs(rng, 120)
    costs = [None, -5, 0, 1, 7, 52, 92, 100, 101, 300, 999, 1000, 1414, 4999, 9999, 10000, 123456]
    fold_sample = ([chr(c) for c in range(0x20, 0x600)] + [chr(c) for c in range(0x10A0, 0x1100)]
                   + [chr(c) for c in range(0x13A0, 0x1400)] + [chr(c) for c in range(0x1E00, 0x2000)]
                   + [chr(c) for c in range(0xAB70, 0xABC0)] + [chr(c) for c in range(0xFB00, 0xFB18)]
                   + ["ΑΣ ΟΔΟΣ", "Straße", "İSTANBUL", "ǅ", "𝔉"])
    fold_sample = [s for s in fold_sample if not (len(s) == 1 and 0xD800 <= ord(s) <= 0xDFFF)]
    year_parts = ["", "-", "500", "1950", "1800", "-1800", "500BCE", "1450 bc", "1900 AD", "\u0661\u0669\u0660\u0660",
                  "ce", "x"]
    seps = ["", "-", "..", " to ", "\u2013", " - ", "--", "to"]
    year_texts = sorted({f"{a}{sep}{b}" for a in year_parts for sep in seps for b in year_parts})
    payload = {"weights": ranking.weights_payload({}), "cases": rank_cases(), "rows": rows, "runs": runs,
               "costs": costs, "fold": fold_sample, "years": year_texts}
    (tmp_path / "in.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "ranker.js").write_text(block(page_html(), "ranker"), encoding="utf-8")
    (tmp_path / "run.js").write_text(NODE_RUNNER, encoding="utf-8")
    res = subprocess.run([NODE, str(tmp_path / "run.js"), str(tmp_path / "ranker.js"), str(tmp_path / "in.json")],
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["selfcheck"]["ok"], out["selfcheck"]["fails"]
    nonempty = 0
    for run, js in zip(runs, out["runs"]):
        py = [[r["id"], r["score"], r["rank"], r["achievable_used"]]
              for r in ranking.rank(rows, run["options"], run["filters"])]
        assert js == py, run
        nonempty += bool(py)
    assert nonempty > 60  # the random filters still leave most runs with rows to compare
    starred_runs = [i for i, r in enumerate(runs) if r["filters"].get("starred_only") is True]
    assert len(starred_runs) > 20 and sum(1 for i in starred_runs if out["runs"][i]) > 10
    assert sum(1 for r in runs if "budget_min" in r["filters"] or "budget_max" in r["filters"]) > 30
    assert sum(1 for r in rows if r.get("achievable") is None) > 30  # old cards: the solvable_now fallback
    assert sum(1 for r in rows if "patent" in str(r.get("payoff"))) > 20
    assert sum(1 for run in runs if "patent" in run["options"]) > 15
    assert sum(1 for run in runs if run["filters"].get("search") in ("harvard", "223275", "dasch")) > 3
    unknown_market = sum(1 for r in rows if r.get("market") is None)
    assert unknown_market > 20 and len(rows) - unknown_market > 60
    for cost, js in zip(costs, out["cheap"]):
        assert js == pytest.approx(ranking.cheapness(cost), rel=1e-12, abs=1e-12)
    bad = [(s, js) for s, js in zip(fold_sample, out["fold"]) if js != s.casefold()]
    assert bad == []


    def py_years(text):
        try:
            return list(ranking.parse_years(text))
        except ValueError:
            return "error"

    mismatched = [(t, js, py_years(t)) for t, js in zip(year_texts, out["years"]) if js != py_years(t)]
    assert len(year_texts) > 500 and mismatched == []


# Text the two number parsers once read differently (JS Number vs Python float): hex, digit
# underscores, other scripts' digits, inf/nan spellings, signs, exponents, junk.
NUMBER_TEXTS = ["0x10", "0X1f", "0b1", "0o7", "1_0", "1__0", "_1", "1_", "1_0.5_5", "1e1_0", "1_e1", "١٢", "٣.٥",
                "１０", "inf", "-inf", "+INF", "Infinity", "-infinity", "iNfInItY", "nan", "-NaN", "1e400", "-1e400",
                " 42 ", "\u00a045\u2003", "+7", "-0", ".5", "5.", ".", "e5", "1e", "1e+2", "1E-2", "1.5e1", "12abc",
                "", " ", "1 0", "$5", "5%", "true", "None", "null", "0.0", "100", "250", "1000", "9999.5", "-20"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_js_number_text_matches_python_float(tmp_path):
    # regression: market '0x10' counted as 16 in JS but was unknown in Python ('1_0' the other way round),
    # so the same raw rows ranked differently (up to 10 points)
    rows = []
    for i, text in enumerate(NUMBER_TEXTS, start=1):
        base = {"id": i, "title": f"row {i}", "source": "patents", "year": 1930, "difficulty": "easy",
                "category": None, "why_line": "", "excerpt": "", "status": "new", "obvious_combination": False}
        rows.append({**base, "solvable_now": 60, "proof": 40, "payout": 30, "market": text, "ownable": 50,
                     "recognition": 20, "impact": 70, "crowded": 10, "cost_usd": 300})
        # proof and cost_usd stay numbers: the tie-breaks compare them raw (real rows hold integers)
        rows.append({**base, "id": 1000 + i, "title": f"row {1000 + i}", "solvable_now": text, "proof": 40,
                     "payout": text, "market": 50, "ownable": text, "recognition": 20, "impact": text,
                     "crowded": text, "cost_usd": 300})
    runs = [{"options": opts, "filters": {}} for opts in ([], ["money"], ["cheapest", "patent"])]
    payload = {"weights": ranking.weights_payload({}), "cases": rank_cases(), "rows": rows, "runs": runs,
               "costs": NUMBER_TEXTS, "fold": [], "years": []}
    (tmp_path / "in.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "ranker.js").write_text(block(page_html(), "ranker"), encoding="utf-8")
    (tmp_path / "run.js").write_text(NODE_RUNNER, encoding="utf-8")
    res = subprocess.run([NODE, str(tmp_path / "run.js"), str(tmp_path / "ranker.js"), str(tmp_path / "in.json")],
                         capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    for run, js in zip(runs, out["runs"]):
        py = [[r["id"], r["score"], r["rank"], r["achievable_used"]]
              for r in ranking.rank(rows, run["options"], run["filters"])]
        assert js == py, run
    for text, js in zip(NUMBER_TEXTS, out["cheap"]):
        assert js == pytest.approx(ranking.cheapness(text), rel=1e-12, abs=1e-12), text
    by_id = {r["id"]: r for r in ranking.rank(rows, [], {})}
    assert by_id[1 + NUMBER_TEXTS.index("0x10")]["score"] == by_id[1 + NUMBER_TEXTS.index("")]["score"]  # unknown
    assert ranking.rank_values({"market": "1_0"})["market"] == 10.0
    assert ranking.rank_values({"proof": "inf", "market": "nan"})["proof"] == 0.0  # not a crash


# ----------------------------------------------------------------------------- browser render


PLAYWRIGHT_SCRIPT = textwrap.dedent("""
    const { chromium } = require("playwright");
    const [url, shot, detailShot] = process.argv.slice(2);
    (async () => {
      const browser = await chromium.launch();
      const page = await browser.newPage({ viewport: { width: 1320, height: 1000 } });
      const problems = [];
      page.on("pageerror", e => problems.push("pageerror: " + e.message));
      page.on("console", m => { if (m.type() === "error") problems.push("console: " + m.text()); });
      page.on("request", r => { if (!r.url().startsWith(url)) problems.push("external request: " + r.url()); });
      await page.goto(url);
      await page.waitForSelector(".r.one");
      const out = {};
      out.selfcheck = await page.evaluate(() => window.__archivedSelfCheck);
      out.rows = await page.$$eval("#rows .r", els => els.map(e => e.querySelector(".t").textContent));
      out.next = await page.textContent(".r.one .tag");
      out.counts = await page.textContent("#counts");
      out.pwned = await page.evaluate(() => window.__pwned === 1 || document.querySelectorAll("#rows img").length > 0);
      // rank by money: instant re-rank in the browser
      await page.click("#f-rank button:has-text('money')");
      out.moneyRows = await page.$$eval("#rows .r", els => els.map(e => e.querySelector(".t").textContent));
      // "/" focuses search; typing filters
      await page.keyboard.press("/");
      out.focused = await page.evaluate(() => document.activeElement.id);
      await page.keyboard.type("night");
      out.searchRows = await page.$$eval("#rows .r", els => els.length);
      await page.fill("#q", "");
      await page.dispatchEvent("#q", "input");
      // one source -> category line appears
      await page.click("#f-source button:has-text('patents')");
      out.catVisible = await page.isVisible("#f-cat");
      out.patentRows = await page.$$eval("#rows .r .w:nth-child(5)", els => els.map(e => e.textContent));
      await page.click("#f-source button:has-text('all')");
      out.catHidden = !(await page.isVisible("#f-cat"));
      // expand the injection row: everything is text, links are http(s) only
      await page.click("#rows .r:has-text('<img')");
      await page.waitForSelector(".d");
      out.detail = await page.textContent(".d");
      out.links = await page.$$eval(".d a", els => els.map(a => a.href));
      out.pwned2 = await page.evaluate(() => window.__pwned === 1 || document.querySelectorAll("#rows img, #rows script").length > 0);
      await page.click("#rows .r:has-text('<img')");
      // star the NEXT row, then reload: status and filters persist
      await page.click(".r.one");
      await page.click(".d .sb button:has-text('star')");
      await page.waitForSelector(".d .sb button.on");
      await page.fill(".d textarea.note", "fake note from the browser test");
      await page.click("#q");
      await page.waitForSelector(".d .saved:has-text('saved')");
      await page.reload();
      await page.waitForSelector(".r.one");
      out.moneyStillOn = await page.$eval("#f-rank button:has-text('money')", b => b.classList.contains("on"));
      const board = await page.evaluate(() => fetch("/api/board").then(r => r.json()));
      out.starred = board.filter(r => r.starred === true).map(r => [r.title, r.note, r.status]);
      out.foot = await page.textContent("#job");
      // the screenshot: rank by money + recognition, like the mockup
      await page.click("#f-rank button:has-text('recognition')");
      await page.mouse.move(0, 0);
      await page.screenshot({ path: shot, fullPage: true });
      // light theme + an open row
      await page.click("#theme");
      out.light = await page.evaluate(() => document.documentElement.classList.contains("light")
        && getComputedStyle(document.documentElement).backgroundColor === "rgb(230, 230, 230)");
      await page.click("#rows .r:nth-child(2)");
      await page.screenshot({ path: detailShot, fullPage: true });
      await page.click("#theme");
      out.problems = problems;
      await browser.close();
      process.stdout.write(JSON.stringify(out));
    })().catch(e => { console.error(e && e.stack || String(e)); process.exit(1); });
""")


def _playwright_ready() -> str | None:
    if NODE is None:
        return "node is not installed"
    probe = subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True, text=True)
    return None if probe.returncode == 0 else "the playwright node package is not installed"


def screenshot_rows(conn) -> None:
    """FAKE rows shaped like docs/mockup.html's sample rows (which are fake too)."""
    add_row(conn, 1, source="ciphers", title="1800s diplomatic letter", year=1834, cost=0, payoff="name it",
            difficulty="medium", why="famous, 100% provable", solvable_now=85, proof=100, payout=40,
            ownable=70, recognition=95, impact=40, crowded=30)
    add_row(conn, 2, source="prizes", title="Open water-purity prize", year=1946, cost=300, payoff="prize",
            difficulty="medium", why="old problem, prize still open", solvable_now=75, proof=85, payout=90,
            ownable=50, recognition=80, impact=80, crowded=40)
    add_row(conn, 3, source="ciphers", title="WWII field message", year=1943, cost=0, payoff="name it",
            why="short text, solver handles it", solvable_now=90, proof=95, payout=10, ownable=60,
            recognition=60, impact=20, crowded=45)
    add_row(conn, 4, source="skyplates", title="Vanishing star candidate", year=1925, cost=0, payoff="name it",
            difficulty="medium", why="new object = your name", solvable_now=70, proof=70, payout=0,
            ownable=80, recognition=75, impact=40, crowded=20)
    add_row(conn, 5, title="Fog-catching mesh frame", year=1934, cost=90, category="water",
            why="sim the mesh, print it", solvable_now=80, proof=70, payout=40, ownable=55, recognition=30,
            impact=75, crowded=50, excerpt="A NIGHT and fog collecting frame (fake excerpt).")
    add_row(conn, 6, title="Night-sky radiative panel", year=1936, cost=260, difficulty="medium",
            why="sellable kit, modest credit", solvable_now=75, proof=65, payout=50, ownable=40, recognition=25,
            impact=70, crowded=55, obvious_combination=True)
    add_row(conn, 7, title="Evaporative cooler", year=1914, cost=140, payoff="patent?",
            why="useful, low fame", solvable_now=60, proof=60, payout=30, ownable=45, recognition=10,
            impact=55, crowded=70)
    add_row(conn, 8, source="prizes", title='<img src=x onerror="window.__pwned=1"> escaping check',
            year=1900, cost=5000, difficulty="extreme", payoff="prize", why="<b>scraped text stays text</b>",
            excerpt="<script>window.__pwned=1</script> javascript:alert(1) https://example.org/fake/evidence",
            evidence={"verify": {"sources": [{"url": "https://example.org/fake/source", "supports": "fake"},
                                             "javascript:alert(1)"],
                                 "prior_art": "a model wrote https://example.org/fake/unverified"},
                      "reasons": {"payout": "per https://example.org/fake/invented-reason"},
                      "html": "<img src=x onerror=alert(1)>"},
            solvable_now=10, proof=20, payout=60, ownable=10, recognition=30, impact=10, crowded=80)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(_playwright_ready() is not None, reason=str(_playwright_ready()))
def test_page_renders_in_chromium(findings, tmp_path):
    import uvicorn

    conn = db.connect()
    screenshot_rows(conn)
    conn.close()
    shot = os.environ.get("ARCHIVED_UI_SHOT") or str(tmp_path / "ui.png")
    detail = re.sub(r"(\.png)?$", "-detail.png", shot, count=1)
    Path(shot).parent.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(server.create_app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not srv.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert srv.started
        script = tmp_path / "pw.js"
        script.write_text(PLAYWRIGHT_SCRIPT, encoding="utf-8")
        res = subprocess.run([NODE, str(script), f"http://127.0.0.1:{port}/", shot, detail],
                             capture_output=True, text=True, timeout=120)
        if res.returncode != 0 and "Executable doesn't exist" in res.stderr:
            pytest.skip("playwright has no chromium build installed")
        assert res.returncode == 0, res.stderr
        out = json.loads(res.stdout)
    finally:
        srv.should_exit = True
        thread.join(10)

    assert out["problems"] == []  # no JS errors, no CSP violations, no external requests
    assert out["selfcheck"]["ok"] and out["selfcheck"]["checked"] >= 30
    assert out["next"] == "NEXT"
    conn = db.connect()
    expected = [r["title"] for r in ranking.rank(db.board(conn))]
    expected_money = [r["title"] for r in ranking.rank(db.board(conn), ["money"])]
    conn.close()
    assert out["rows"] == expected and out["moneyRows"] == expected_money
    assert out["counts"].startswith("8 scanned · 8 ranked · findings/ is private")
    assert out["focused"] == "q" and out["searchRows"] == 2
    assert out["catVisible"] and out["catHidden"]
    assert set(out["patentRows"]) == {"PATENT"}
    assert not out["pwned"] and not out["pwned2"]
    assert "<img src=x onerror" in out["detail"] and "javascript:alert(1)" in out["detail"]
    assert all(h.startswith(("https://", "http://")) for h in out["links"])
    assert "https://example.org/fake/8" in out["links"]
    # only verified sources become links; URLs a model wrote stay plain text
    assert "https://example.org/fake/source" in out["links"]
    assert not any("unverified" in h or "invented-reason" in h for h in out["links"])
    assert "https://example.org/fake/unverified" in out["detail"]
    assert any(h.startswith("https://patents.google.com/?q=") for h in out["links"])
    assert any(h.startswith("https://github.com/search?q=") for h in out["links"])
    assert any(h.startswith("https://scholar.google.com/scholar?q=") for h in out["links"])
    assert out["moneyStillOn"]
    assert out["starred"] == [[expected_money[0], "fake note from the browser test", "new"]]
    assert "1 starred" in out["foot"]
    assert out["light"]
    assert Path(shot).stat().st_size > 10_000
