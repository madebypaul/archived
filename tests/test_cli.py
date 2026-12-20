"""cli.py: reminder, every command, lazy pipeline/server imports. No network."""

from __future__ import annotations

import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from archived import cli, config, db
from archived.models import RawRecord, ScoreCard


@pytest.fixture
def findings(tmp_path, monkeypatch):
    path = tmp_path / "findings"
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(path))
    monkeypatch.chdir(tmp_path)
    return path


def seed(n=1, source="patents", difficulty="easy", status=None, **kw):
    conn = db.connect()
    pid, _ = db.upsert_project(conn, RawRecord(
        source=source, source_id=f"TEST-{n}", title=kw.pop("title", f"Test record {n}"),
        year=kw.pop("year", 1930), link=f"https://example.org/test/{n}", excerpt="x"))
    base = dict(project_id=pid, solvable_now=50, proof=50, payout=50, ownable=50, recognition=50,
                impact=50, crowded=50, cost_usd=100, difficulty=difficulty, payoff="build",
                why_it_died="UNKNOWN", what_changed="w", why_line=f"why {n}", first_test="t",
                physics_risk="p", model="m", prompt_version="v1", stage="llm")
    base.update(kw)
    db.save_score(conn, ScoreCard(**base))
    if status:
        db.set_status(conn, pid, status)
    conn.close()
    return pid


def fake_module(monkeypatch, name, **attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)
    return mod


def test_reminder_on_every_start(findings, capsys):
    for argv in (["top"], ["--help"], [], ["counts"], ["brief", "1"]):
        cli.main(argv)
        assert config.REMINDER in capsys.readouterr().err


def test_help_and_usage_codes(findings, capsys):
    assert cli.main(["--help"]) == 0
    assert cli.main([]) == cli.EXIT_USAGE
    assert cli.main(["top", "--rank-by", "fame"]) == cli.EXIT_USAGE
    assert "unknown rank option" in capsys.readouterr().err
    assert cli.main(["top", "--difficulty", "trivial"]) == cli.EXIT_USAGE
    assert cli.main(["top", "--years", "soon"]) == cli.EXIT_USAGE
    assert cli.main(["find-more", "--source", "stamps"]) == cli.EXIT_USAGE
    assert cli.main(["serve", "--port", "70000"]) == cli.EXIT_USAGE


def test_top_empty(findings, capsys):
    assert cli.main(["top"]) == 0
    assert "nothing ranked yet" in capsys.readouterr().out
    assert (findings / "archived.db").is_file()


def test_top_ranks_and_filters(findings, capsys):
    low = seed(1, impact=0, title="Low impact")
    high = seed(2, impact=100, title="High impact")
    seed(3, source="ciphers", difficulty="hard", title="Cipher one")
    seed(4, title="Skipped one", status="skipped", impact=100, payout=100)
    assert cli.main(["top"]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()[:1].isdigit()]
    assert "NEXT High impact" in lines[0] and f" {high} " in lines[0]
    assert "Low impact" in out and "Skipped one" not in out

    cli.main(["top", "--source", "ciphers"])
    out = capsys.readouterr().out
    assert "Cipher one" in out and "High impact" not in out

    cli.main(["top", "--difficulty", "easy", "--n", "1"])
    out = capsys.readouterr().out
    assert "High impact" in out and "Low impact" not in out and "1 shown of 2 matching" in out

    cli.main(["top", "--all", "--search", "skipped"])
    assert "Skipped one" in capsys.readouterr().out

    cli.main(["top", "--years", "1800-1900"])
    assert "no project matches" in capsys.readouterr().out

    cli.main(["top", "--category", "cooling"])
    assert "--category only applies" in capsys.readouterr().err
    assert low


def test_top_budget_min_max(findings, capsys):
    seed(1, title="Free one", cost_usd=0)
    seed(2, title="Cheap one", cost_usd=90)
    seed(3, title="Mid one", cost_usd=500)
    seed(4, title="Pricey one", cost_usd=5000)
    seed(5, title="Unknown cost one", cost_usd=None)

    def titles(*argv):
        assert cli.main(["top", *argv]) == 0
        out = capsys.readouterr().out
        return {t for t in ("Free one", "Cheap one", "Mid one", "Pricey one", "Unknown cost one") if t in out}, out

    got, _ = titles()
    assert got == {"Free one", "Cheap one", "Mid one", "Pricey one", "Unknown cost one"}  # no bound keeps unknown
    got, out = titles("--budget-max", "500")
    assert got == {"Free one", "Cheap one", "Mid one"} and "budget <= $500 (unknown cost hidden)" in out
    got, out = titles("--budget-min", "100", "--budget-max", "1,000")
    assert got == {"Mid one"} and "budget $100-$1,000" in out
    got, out = titles("--budget-min", "1000", "--budget-max", "90")  # swapped, both inclusive
    assert got == {"Cheap one", "Mid one"} and "budget $90-$1,000" in out
    got, out = titles("--budget-min", "0")
    assert got == {"Free one", "Cheap one", "Mid one", "Pricey one"} and "budget >= $0" in out


@pytest.mark.parametrize("argv,needle", [
    (["top", "--budget", "1k"], "--budget was replaced by --budget-min USD and --budget-max USD"),
    (["top", "--budget=any"], "--budget was replaced by --budget-min USD and --budget-max USD"),
    (["verify", "--budget", "1k"], "--budget was replaced by --budget-min USD and --budget-max USD"),
    (["top", "--budget"], "--budget was replaced"),
    (["top", "--budget-max", "-5"], "must be 0 or more"),
    (["top", "--budget-min", "abc"], "must be a number of US dollars"),
    (["top", "--budget-max", "1k"], "must be a number of US dollars"),
])
def test_budget_flags_usage_errors(findings, capsys, argv, needle):
    assert cli.main(argv) == cli.EXIT_USAGE
    assert needle in capsys.readouterr().err


def test_top_strips_terminal_escapes(findings, capsys):
    seed(1, title="Evil\x1b]0;pwned\x07 title", why_line="\x1b[2Jclear")
    cli.main(["top"])
    assert "\x1b" not in capsys.readouterr().out


def test_brief_command(findings, capsys):
    pid = seed(1, title="Fog mesh")
    assert cli.main(["brief", str(pid)]) == 0
    path = findings / "briefs" / f"{pid}-fog-mesh.md"
    assert path.is_file() and str(path) in capsys.readouterr().out
    assert cli.main(["brief", "999"]) == cli.EXIT_ERROR
    assert "no project with id 999" in capsys.readouterr().err


def test_status_and_export_starred(findings, capsys):
    pid = seed(1, title="Star me")
    seed(2, title="Leave me")
    assert cli.main(["status", str(pid), "working", "--note", "promising"]) == 0
    assert f"{pid}: working" in capsys.readouterr().out
    assert cli.main(["star", str(pid)]) == 0
    assert f"{pid}: starred (status working)" in capsys.readouterr().out
    assert cli.main(["export-starred"]) == 0
    assert "(1 starred)" in capsys.readouterr().out
    md = (findings / "starred.md").read_text()
    assert "Star me" in md and "promising" in md and "Leave me" not in md and "my status working" in md
    assert cli.main(["star", str(pid), "--off"]) == 0
    assert f"{pid}: not starred (status working)" in capsys.readouterr().out
    assert cli.main(["export-starred"]) == 0
    assert "(0 starred)" in capsys.readouterr().out
    assert cli.main(["star", "999"]) == cli.EXIT_ERROR
    assert "no project with id 999" in capsys.readouterr().err
    assert cli.main(["star", "x"]) == cli.EXIT_USAGE
    assert cli.main(["status", "999", "starred"]) == cli.EXIT_ERROR
    assert cli.main(["status", str(pid), "loved"]) == cli.EXIT_USAGE


def test_status_starred_is_an_alias_for_star(findings, capsys):
    pid = seed(1, title="Star me", status="working")
    assert cli.main(["status", str(pid), "starred", "--note", "promising"]) == 0
    assert f"{pid}: starred (status working;" in capsys.readouterr().out
    conn = db.connect()
    try:
        assert db.get_status(conn, pid) == {"status": "working", "note": "promising", "starred": True}
    finally:
        conn.close()
    assert cli.main(["status", str(pid), "solved"]) == 0  # the star stays through a status change
    assert f"{pid}: solved (starred)" in capsys.readouterr().out


def test_top_starred(findings, capsys):
    a = seed(1, title="Starred working", status="working")
    seed(2, title="Plain one", impact=100)
    c = seed(3, title="Starred skipped", status="skipped")
    for pid in (a, c):
        assert cli.main(["star", str(pid)]) == 0
    capsys.readouterr()
    assert cli.main(["top", "--starred"]) == 0
    out = capsys.readouterr().out
    assert "Starred working" in out and "Plain one" not in out and "Starred skipped" not in out
    assert "starred only" in out and "1 shown of 1 matching" in out
    assert cli.main(["top", "--starred", "--all"]) == 0
    out = capsys.readouterr().out
    assert "Starred working" in out and "Starred skipped" in out and "Plain one" not in out
    assert cli.main(["star", str(a), "--off"]) == 0
    capsys.readouterr()
    assert cli.main(["top", "--starred"]) == 0
    assert "nothing starred matches" in capsys.readouterr().out


def test_counts_command(findings, capsys):
    seed(1)
    assert cli.main(["counts"]) == 0
    assert "1 scanned | 0 dropped | 1 scored | 1 ranked" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["find-more"], ["score"], ["verify"], ["import", "--source", "patents", "data.csv"],
])
def test_pipeline_missing_is_a_clear_message(findings, monkeypatch, capsys, argv):
    (findings.parent / "data.csv").write_text("x\n")
    monkeypatch.setitem(sys.modules, "archived.pipeline", None)  # import fails like a missing module
    assert cli.main(argv) == cli.EXIT_MISSING
    err = capsys.readouterr().err
    assert "archived.pipeline is not built yet" in err


def test_pipeline_without_function(findings, monkeypatch, capsys):
    fake_module(monkeypatch, "archived.pipeline")
    assert cli.main(["score"]) == cli.EXIT_MISSING
    assert "has no run_score()" in capsys.readouterr().err


def test_pipeline_calls_use_the_contract(findings, monkeypatch, capsys):
    calls = []

    def rec(name):
        def fn(*args):
            calls.append((name, args))
            return {"fetched": 0, "calls_used": 0}
        return fn

    fake_module(monkeypatch, "archived.pipeline", run_find_more=rec("find"), run_import=rec("import"),
                run_score=rec("score"), run_verify=rec("verify"))
    data = findings.parent / "bulk.jsonl"
    data.write_text("{}\n")

    assert cli.main(["find-more"]) == 0
    assert cli.main(["find-more", "--source", "sky plates", "--limit", "5", "--max-calls", "3"]) == 0
    assert cli.main(["import", "--source", "patents", str(data), "--max-calls", "0"]) == 0
    assert cli.main(["score"]) == 0
    assert cli.main(["verify", "--top", "3", "--rank-by", "money,recognition", "--source", "prizes",
                     "--difficulty", "easy,medium", "--budget-max", "1000", "--budget-min", "$50",
                     "--years", "1800-1950", "--starred"]) == 0

    (n0, a0), (n1, a1), (n2, a2), (n3, a3), (n4, a4) = calls
    assert n0 == "find" and a0[1:] == (None, 100, 25)
    assert n1 == "find" and a1[1:] == ("astronomy", 5, 3)
    assert n2 == "import" and a2[1] == "patents" and Path(a2[2]) == data and a2[3] == 0
    assert n3 == "score" and a3[1:] == (25,)
    assert n4 == "verify" and a4[1] == 3 and a4[2] == ["money", "recognition"] and a4[4] == 25
    filters = a4[3]
    assert filters["sources"] == ["prizes"] and filters["difficulty"] == ["easy", "medium"]
    assert filters["budget_min"] == 50 and filters["budget_max"] == 1000 and filters["years"] == (1800, 1950)
    assert filters["starred_only"] is True
    assert "budget" not in filters
    assert all(hasattr(args[0], "execute") for _, args in calls)  # a sqlite connection
    out = capsys.readouterr().out
    assert "fetched: 0" in out and "scanned" in out


def test_import_missing_file(findings, monkeypatch, capsys):
    fake_module(monkeypatch, "archived.pipeline", run_import=lambda *a: None)
    assert cli.main(["import", "--source", "patents", "nope.csv"]) == cli.EXIT_ERROR
    assert "no such file" in capsys.readouterr().err


def test_source_unavailable_is_reported(findings, monkeypatch, capsys):
    from archived.sources.base import SourceUnavailable

    def boom(*a):
        raise SourceUnavailable("set GOOGLE_APPLICATION_CREDENTIALS first")

    fake_module(monkeypatch, "archived.pipeline", run_find_more=boom)
    assert cli.main(["find-more", "--source", "patents"]) == cli.EXIT_ERROR
    assert "source unavailable: set GOOGLE_APPLICATION_CREDENTIALS" in capsys.readouterr().err


def test_serve_missing_and_local_only(findings, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "archived.server", None)
    assert cli.main(["serve"]) == cli.EXIT_MISSING
    assert "archived.server is not built yet" in capsys.readouterr().err

    seen = {}
    fake_module(monkeypatch, "archived.server", app=object())
    fake_module(monkeypatch, "uvicorn", run=lambda app, host, port: seen.update(host=host, port=port))
    assert cli.main(["serve", "--port", "9999"]) == 0
    assert seen == {"host": "127.0.0.1", "port": 9999}


def test_python_dash_m(tmp_path):
    env = dict(os.environ, ARCHIVED_FINDINGS_DIR=str(tmp_path / "f"),
               PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    p = subprocess.run([sys.executable, "-m", "archived", "counts"], cwd=tmp_path, env=env,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert config.REMINDER in p.stderr and "0 scanned" in p.stdout


def test_config_findings_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ARCHIVED_FINDINGS_DIR", raising=False)
    assert config.findings_dir(create=False) == tmp_path / "findings"
    assert not (tmp_path / "findings").exists()
    assert config.findings_dir() == tmp_path / "findings" and (tmp_path / "findings").is_dir()
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", "private/f")
    assert config.findings_dir() == tmp_path / "private" / "f"


def test_config_loads_dotenv_without_overriding(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ARCHIVED_TEST_FROM_DOTENV=yes\nARCHIVED_TEST_KEEP=dotenv\n")
    monkeypatch.delenv("ARCHIVED_TEST_FROM_DOTENV", raising=False)
    monkeypatch.setenv("ARCHIVED_TEST_KEEP", "real")
    config.load_env(force=True)
    try:
        assert config.env("ARCHIVED_TEST_FROM_DOTENV") == "yes"
        assert config.env("ARCHIVED_TEST_KEEP") == "real"
        assert config.env("ARCHIVED_TEST_MISSING", "dflt") == "dflt"
    finally:
        os.environ.pop("ARCHIVED_TEST_FROM_DOTENV", None)


# ----------------------------------------------------------------------------- regressions


@pytest.mark.parametrize("argv,fn", [
    (["score"], "run_score"),
    (["verify", "--top", "2"], "run_verify"),
    (["find-more", "--source", "patents"], "run_find_more"),
])
def test_runs_that_report_an_error_exit_1(findings, monkeypatch, capsys, argv, fn):
    fake_module(monkeypatch, "archived.pipeline", **{fn: lambda *a, **k: {"scored": 0, "error": "no key set"}})
    assert cli.main(argv) == cli.EXIT_ERROR
    assert "error: no key set" in capsys.readouterr().err


def test_clean_runs_exit_0(findings, monkeypatch, capsys):
    fake_module(monkeypatch, "archived.pipeline", run_score=lambda *a, **k: {"scored": 1})
    assert cli.main(["score"]) == cli.EXIT_OK


def test_malformed_import_file_exits_1_not_2(findings, capsys):
    bad = findings.parent / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert cli.main(["import", "--source", "ciphers", str(bad)]) == cli.EXIT_ERROR
    assert "error:" in capsys.readouterr().err
    # bad command-line usage is still exit 2
    assert cli.main(["top", "--years", "nonsense"]) == cli.EXIT_USAGE


def test_counts_and_top_show_waiting_and_approximate_years(findings, capsys):
    conn = db.connect()
    pid, _ = db.upsert_project(conn, RawRecord(source="ciphers", source_id="TEST-9", title="Approx cipher",
                                               year=1700, link="https://example.org/test/9",
                                               extra={"year_approx": True, "year_text": "18th century"}))
    db.upsert_project(conn, RawRecord(source="patents", source_id="TEST-10", title="Waiting",
                                      year=1930, link="https://example.org/test/10"))
    db.save_score(conn, ScoreCard(project_id=pid, solvable_now=50, proof=50, payout=50, ownable=50,
                                  recognition=50, impact=50, crowded=50, cost_usd=1, difficulty="easy",
                                  payoff="name it", why_it_died="UNKNOWN", what_changed="w", why_line="w",
                                  first_test="t", physics_risk="p", stage="llm"))
    conn.close()
    assert cli.main(["counts"]) == 0
    assert "1 waiting for a score" in capsys.readouterr().out
    assert cli.main(["top"]) == 0
    assert "c.1700" in capsys.readouterr().out
