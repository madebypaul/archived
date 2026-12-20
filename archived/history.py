"""The history view: every kept record, scored or not, oldest first.

The board (db.board) ranks what has a scorecard. This is the other way in: the whole
archive on a timeline, with counts per source, century and decade. Read only, no model
calls, no network.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Any

from archived import db
from archived.models import SOURCE_LABELS, SOURCES

MAX_LIMIT = 500
DEFAULT_LIMIT = 200


def century(year: int) -> int:
    """The hundred a year falls in, by its leading digits: 1870 -> 1800, -1850 -> -1800.
    Years 1-99 and 99-1 BC are their own two groups: 0 and -1."""
    if -100 < year < 0:
        return -1
    return int(year / 100) * 100


def century_bounds(key: int) -> tuple[int, int]:
    """First and last year of a century() group, earliest first."""
    if key == -1:
        return (-99, -1)
    return (key - 99, key) if key < 0 else (key, key + 99)


def century_label(key: int) -> str:
    if key == 0:
        return "1-99"
    if key == -1:
        return "99-1 BC"
    return f"{-key}s BC" if key < 0 else f"{key}s"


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


def _periods(years: dict[int | None, int]) -> list[dict]:
    """Centuries in time order, undated last."""
    groups: dict[int, int] = {}
    for year, n in years.items():
        if year is not None:
            groups[century(year)] = groups.get(century(year), 0) + n
    out = []
    for key in sorted(groups, key=lambda k: century_bounds(k)[0]):
        lo, hi = century_bounds(key)
        out.append({"label": century_label(key), "from": lo, "to": hi, "count": groups[key]})
    if years.get(None):
        out.append({"label": "undated", "from": None, "to": None, "count": years[None]})
    return out


def _decades(years: dict[int | None, int], key: int) -> list[dict]:
    """The decades of one century that hold anything. BC centuries stay whole."""
    if key < 0:
        return []
    groups: dict[int, int] = {}
    for year, n in years.items():
        if year is not None and century(year) == key:
            groups[year // 10 * 10] = groups.get(year // 10 * 10, 0) + n
    return [{"label": f"{d}s" if d else "1-9", "from": d or 1, "to": d + 9, "count": groups[d]} for d in sorted(groups)]


def timeline(conn: sqlite3.Connection, *, source: str | None = None, year_from: int | None = None,
             year_to: int | None = None, undated: bool = False, q: str = "",
             offset: int = 0, limit: int = DEFAULT_LIMIT) -> dict:
    """One page of records plus the counts to browse by. Each count applies every other
    filter, so a source's number is what picking it would show."""
    if source and source not in SOURCES:
        raise ValueError(f"unknown source {source!r}; use one of {', '.join(SOURCES)}")
    if not 1 <= limit <= MAX_LIMIT or offset < 0:
        raise ValueError(f"limit must be 1-{MAX_LIMIT} and offset 0 or more")
    if year_from is not None and year_to is not None and year_from > year_to:
        year_from, year_to = year_to, year_from

    def in_years(year: int | None) -> bool:
        if undated:
            return year is None
        if year_from is None and year_to is None:
            return True
        return year is not None and (year_from is None or year >= year_from) and (year_to is None or year <= year_to)

    found = _matches(conn, q)
    picked = [r[0] for r in found if (not source or r[1] == source) and in_years(r[2])]
    by_source = Counter(r[1] for r in found if in_years(r[2]))
    years = Counter(r[2] for r in found if not source or r[1] == source)
    dated = [r[2] for r in found if r[2] is not None and (not source or r[1] == source) and in_years(r[2])]
    one = (not undated and year_from is not None and year_to is not None
           and century(year_from) == century(year_to))
    return {
        "total": len(picked),
        "offset": offset,
        "first": dated[0] if dated else None,  # _matches sorts by year
        "last": dated[-1] if dated else None,
        "rows": _rows(conn, picked[offset:offset + limit]),
        "sources": [{"source": s, "label": SOURCE_LABELS.get(s, s.upper()), "count": by_source[s]}
                    for s in SOURCES if by_source.get(s)],
        "centuries": _periods(years),
        "decades": _decades(years, century(year_from)) if one else [],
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
