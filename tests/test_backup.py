"""Backup (everything, private) and export (public fields only). FAKE rows throughout."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import closing

import pytest

from archived import backup, cli, db
from archived.models import RawRecord, ScoreCard


@pytest.fixture
def filled(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(tmp_path / "findings"))
    with closing(db.connect()) as conn:
        pid, _ = db.upsert_project(conn, RawRecord(source="patents", source_id="FAKE-1", title="=FAKE()", year=1890,
                                                   link="https://example.org/1", excerpt="fake é excerpt"))
        db.upsert_project(conn, RawRecord(source="ciphers", source_id="FAKE-2", title="Fake tablet", year=-1850,
                                          link="https://example.org/2", extra={"year_approx": True}))
        db.upsert_project(conn, RawRecord(source="patents", source_id="FAKE-3", title="Fake junk", year=None,
                                          link="https://example.org/3"), drop_reason="fake reason")
        db.set_status(conn, pid, "working", "FAKE PRIVATE NOTE")
        db.save_score(conn, ScoreCard(
            project_id=pid, solvable_now=77, proof=50, payout=50, ownable=50, recognition=50, impact=50, crowded=50,
            cost_usd=10, difficulty="easy", payoff="build", why_it_died="MISSING_ENABLER", what_changed="fake",
            why_line="FAKE PRIVATE WHY", first_test="fake", physics_risk="none", model="test",
            prompt_version="test-1", stage="llm"))
    return tmp_path / "findings"


def test_backup_is_a_full_working_copy(filled):
    path = backup.backup()
    assert path.parent == filled / "backups" and [p.name for p in path.parent.iterdir()] == [path.name]
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM projects").fetchone()[0] == 3
        assert conn.execute("SELECT note FROM my_status").fetchone()[0] == "FAKE PRIVATE NOTE"


def test_two_backups_in_one_second_are_both_kept(filled, monkeypatch):
    class Frozen(backup.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2000, 1, 2, 3, 4, 5)
    monkeypatch.setattr(backup, "datetime", Frozen)
    assert [backup.backup().name for _ in range(2)] == ["archived-20000102-030405.db", "archived-20000102-030405-2.db"]
    assert len(list((filled / "backups").iterdir())) == 2


def test_an_export_that_finds_the_csv_open_changes_nothing(filled, monkeypatch):
    files, _ = backup.export()
    before = [f.read_bytes() for f in files]
    real = backup.os.replace

    def locked(src, dst):
        if str(dst).endswith(".csv"):
            raise PermissionError("in use")
        real(src, dst)
    monkeypatch.setattr(backup.os, "replace", locked)
    with pytest.raises(ValueError, match="close it and export again"):
        backup.export(scores=True)
    assert [f.read_bytes() for f in files] == before and len(list(files[0].parent.iterdir())) == 2


def test_export_holds_only_public_fields(filled):
    (as_json, as_csv), n = backup.export()
    assert n == 2 and {p.name for p in as_json.parent.iterdir()} == {"archive.json", "archive.csv"}
    for path in (as_json, as_csv):
        text = path.read_text(encoding="utf-8-sig")
        assert "PRIVATE" not in text and "working" not in text and "solvable_now" not in text and "junk" not in text
    data = json.loads(as_json.read_text(encoding="utf-8"))
    assert [(r["key"], r["year"], r["year_approx"]) for r in data["records"]] == [
        ("ciphers/FAKE-2", -1850, True), ("patents/FAKE-1", 1890, False)]
    assert data["records"][1]["excerpt"] == "fake é excerpt"


def test_spreadsheet_cells_never_start_a_formula(filled):
    (as_json, as_csv), _ = backup.export()
    with as_csv.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[1]["title"] == "'=FAKE()" and rows[0]["year"] == "-1850"
    assert json.loads(as_json.read_text(encoding="utf-8"))["records"][1]["title"] == "=FAKE()"


def test_scores_are_an_opt_in_and_notes_never_leave(filled):
    (as_json, _), _ = backup.export(scores=True)
    text = as_json.read_text(encoding="utf-8")
    assert json.loads(text)["records"][1]["solvable_now"] == 77 and "PRIVATE NOTE" not in text


def test_never_into_a_synced_folder(filled, tmp_path, capsys):
    for command in ("backup", "export"):
        assert cli.main([command, "--to", str(tmp_path / "OneDrive - Fake" / "x")]) != 0
    assert "OneDrive" in capsys.readouterr().err and not (tmp_path / "OneDrive - Fake").exists()
