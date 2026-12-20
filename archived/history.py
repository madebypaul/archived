"""The history view: every kept record, scored or not, oldest first.

The board (db.board) ranks what has a scorecard. This is the other way in: the whole
archive on a timeline, with counts per source and era. Read only, no model calls, no
network.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Any

from archived import db, hunt
from archived.models import SOURCE_LABELS, SOURCES

MAX_LIMIT = 500
DEFAULT_LIMIT = 200


# the jumps beside the year boxes: (label, first year, last year), None = open
ERAS = (("before 1800", None, 1799), ("1800s", 1800, 1899), ("1900-1949", 1900, 1949),
        ("1950-1999", 1950, 1999), ("2000 on", 2000, None))


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _matches(conn: sqlite3.Connection, q: str) -> list[tuple[int, str, int | None]]:
    """(id, source, year) of every kept record that holds all the words, oldest first and
    undated last. Without words this reads only the projects_kept_by_year index."""
    sql, params = "SELECT id, source, year FROM projects INDEXED BY projects_kept_by_year WHERE drop_reason IS NULL", []
    for word in q.split():  # every word must appear, like the board's search
        sql += " AND (title LIKE ? ESCAPE '\\' OR excerpt LIKE ? ESCAPE '\\' OR source_id LIKE ? ESCAPE '\\')"
        params.extend([_like(word)] * 3)
    rows = [(int(r[0]), r[1], r[2]) for r in conn.execute(sql, params)]
    return sorted(rows, key=lambda r: (r[2] is None, r[2] or 0, r[0]))


def _within(year: int | None, lo: int | None, hi: int | None) -> bool:
    return year is not None and (lo is None or year >= lo) and (hi is None or year <= hi)


def _eras(years: dict[int | None, int]) -> list[dict]:
    """The eras that hold anything, in time order, undated last."""
    out = [{"label": label, "from": lo, "to": hi, "count": sum(n for y, n in years.items() if _within(y, lo, hi))}
           for label, lo, hi in ERAS]
    out.append({"label": "undated", "from": None, "to": None, "count": years.get(None, 0)})
    return [e for e in out if e["count"]]


def _sources(source: str | None) -> tuple[str, ...]:
    """"math,physics" -> both; nothing -> every source; "none" -> no source at all."""
    if not source:
        return SOURCES
    if source == "none":
        return ()
    names = tuple(source.split(","))
    for name in names:
        if name not in SOURCES:
            raise ValueError(f"unknown source {name!r}; use one of {', '.join(SOURCES)}")
    return names


def timeline(conn: sqlite3.Connection, *, source: str | None = None, year_from: int | None = None,
             year_to: int | None = None, undated: bool = False, q: str = "", only_hunt: bool = False,
             offset: int = 0, limit: int = DEFAULT_LIMIT) -> dict:
    """One page of records plus the counts to browse by. Each count applies every other
    filter, so a source's number is what picking it would show. source takes several names,
    comma separated; only_hunt keeps the scored records that pass hunt.in_hunt."""
    sources = _sources(source)
    if not 1 <= limit <= MAX_LIMIT or offset < 0:
        raise ValueError(f"limit must be 1-{MAX_LIMIT} and offset 0 or more")
    if year_from is not None and year_to is not None and year_from > year_to:
        year_from, year_to = year_to, year_from

    def in_years(year: int | None) -> bool:
        if undated:
            return year is None
        return (year_from is None and year_to is None) or _within(year, year_from, year_to)

    found = _matches(conn, q)
    if only_hunt:
        keep = {r["id"] for r in db.board(conn) if hunt.in_hunt(r)}
        found = [r for r in found if r[0] in keep]
    picked = [r[0] for r in found if r[1] in sources and in_years(r[2])]
    by_source = Counter(r[1] for r in found if in_years(r[2]))
    years = Counter(r[2] for r in found if r[1] in sources)
    dated = [r[2] for r in found if r[2] is not None and r[1] in sources and in_years(r[2])]
    return {
        "total": len(picked),
        "offset": offset,
        "first": dated[0] if dated else None,  # _matches sorts by year
        "last": dated[-1] if dated else None,
        "rows": _rows(conn, picked[offset:offset + limit]),
        "sources": [{"source": s, "label": SOURCE_LABELS.get(s, s.upper()), "count": by_source[s]}
                    for s in SOURCES if by_source.get(s)],
        "eras": _eras(years),
    }


def _rows(conn: sqlite3.Connection, ids: list[int], extra_keys: str = "") -> list[dict]:
    """Records by id, in that order, with the source's label and "about 1700" year notes."""
    found = {int(r["id"]): dict(r) for r in conn.execute(
        f"SELECT id, source, source_id, title, year, category, extra_json{extra_keys} FROM projects"
        f" WHERE id IN ({','.join('?' for _ in ids)})", ids)}
    out = []
    for r in (found[i] for i in ids):
        r.update(db.year_note(r.pop("extra_json")) if r["year"] is not None else {})
        r.pop("extra_json", None)
        r["source_label"] = SOURCE_LABELS.get(r["source"], r["source"].upper())
        out.append(r)
    return out


def project(conn: sqlite3.Connection, project_id: int) -> dict | None:
    """One kept record with no scorecard needed: what its page shows before it is scored."""
    if conn.execute("SELECT 1 FROM projects WHERE id = ? AND drop_reason IS NULL", (project_id,)).fetchone() is None:
        return None
    out = _rows(conn, [project_id], ", link, excerpt")[0]
    out.update(db.get_status(conn, project_id))
    out["scored"] = db.latest_score(conn, project_id) is not None
    return out
