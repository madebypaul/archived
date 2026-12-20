"""Keeping the archive safe, and getting it out.

`backup()` copies the whole private database, notes and scores included, while the app runs.
`export()` writes only the public record (what it is, when, where it is from) as JSON and CSV:
the files a website would be built from. Scores are an opt-in; notes, stars and statuses are never
written. Both stay on this computer: nothing is uploaded.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from archived import config, db
from archived.models import SCORE_FIELDS, SOURCE_LABELS

RECORD_FIELDS = ("key", "source", "source_label", "title", "year", "year_approx", "year_text",
                 "category", "link", "excerpt")
CARD_FIELDS = (*SCORE_FIELDS, "cost_usd", "difficulty", "payoff", "why_it_died", "what_changed",
               "why_line", "first_test", "physics_risk", "summary", "scored_at")


def _folder(to: str | Path | None, default: str) -> Path:
    """Where to write: a folder in findings/ unless told otherwise, and never one that syncs."""
    folder = Path(to).expanduser().resolve() if to else config.findings_path(default)
    if any(part.lower().startswith("onedrive") for part in folder.parts):
        raise ValueError("that folder is inside OneDrive, which uploads it; pick one that does not sync")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def backup(to: str | Path | None = None) -> Path:
    """A full copy of the database, checked before it gets its final name."""
    folder = _folder(to, "backups")
    name = f"archived-{datetime.now():%Y%m%d-%H%M%S}"
    part = folder / f"{name}-{uuid4().hex[:8]}.part"
    try:
        with closing(db.connect()) as src, closing(sqlite3.connect(part)) as dst:
            src.backup(dst)
            if (state := dst.execute("PRAGMA quick_check").fetchone()[0]) != "ok":
                raise OSError(f"the copy did not pass its check: {state}")
        path, n = folder / f"{name}.db", 1
        while path.exists():  # two in one second: an older backup is never written over
            n += 1
            path = folder / f"{name}-{n}.db"
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)
    return path


def records(conn: sqlite3.Connection, scores: bool = False):
    """Every kept record, oldest first, undated last, as plain public fields."""
    for row in conn.execute(
            "SELECT id, source, source_id, title, year, category, link, excerpt, extra_json FROM projects"
            " WHERE drop_reason IS NULL ORDER BY year IS NULL, year, source, id"):
        rec = dict.fromkeys(RECORD_FIELDS)
        rec.update({k: row[k] for k in ("source", "title", "year", "category", "link", "excerpt")})
        rec["key"] = f"{row['source']}/{row['source_id']}"  # stable: row ids belong to this one database
        rec["source_label"] = SOURCE_LABELS.get(row["source"], row["source"])
        rec["year_approx"] = False
        if row["year"] is not None:
            rec.update(db.year_note(row["extra_json"]))
        if scores:
            card = db.latest_score(conn, row["id"]) or {}
            rec.update({k: card.get(k) for k in CARD_FIELDS})
        yield rec


def _cell(value):
    """Titles are scraped text: one that starts like a formula must not run in a spreadsheet."""
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def export(to: str | Path | None = None, scores: bool = False) -> tuple[list[Path], int]:
    """Write archive.json and archive.csv. Returns the files and how many records they hold."""
    folder = _folder(to, "export")
    with closing(db.connect()) as conn:
        rows = list(records(conn, scores))
    fields = [*RECORD_FIELDS, *(CARD_FIELDS if scores else ())]
    files = [folder / "archive.json", folder / "archive.csv"]
    parts = [f.with_suffix(f.suffix + ".part") for f in files]
    try:
        with parts[0].open("w", encoding="utf-8", newline="\n") as f:
            json.dump({"exported_at": db.now(), "count": len(rows), "records": rows}, f, ensure_ascii=False)
        with parts[1].open("w", encoding="utf-8-sig", newline="") as f:  # the BOM makes Excel read accents
            out = csv.DictWriter(f, fields)
            out.writeheader()
            out.writerows({k: _cell(v) for k, v in r.items()} for r in rows)
        # The CSV goes first: a spreadsheet that has it open locks it, and then both files stay old.
        try:
            os.replace(parts[1], files[1])
        except PermissionError as exc:
            raise ValueError(f"{files[1]} is open in another program; close it and export again") from exc
        os.replace(parts[0], files[0])
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
    return files, len(rows)
