"""SQLite storage (findings/archived.db). Stdlib sqlite3 only.

Rules this module enforces:
- dedupe on (source, source_id); a re-seen record never creates a second row;
- nothing is deleted: dropped records keep a drop_reason, old scorecards stay and
  the newest card (highest id) wins;
- identifiers and links only come from RawRecord (real source data), and a link
  must be an http(s) URL so scraped text can never smuggle in a `javascript:` link.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Collection
from typing import Any

from archived import config
from archived.models import (
    DIFFICULTY,
    HIDDEN_STATUSES,
    NULLABLE_SCORE_FIELDS,
    PAYOFF,
    SCORE_FIELDS,
    SOURCE_LABELS,
    SOURCES,
    STAGES,
    STAR_STATUS_ALIAS,
    STATUSES,
    WHY_DIED,
    RawRecord,
    ScoreCard,
)
from archived.needs import needs

SCHEMA_VERSION = 4  # 2: scores.market (NULL on older cards) and scores.summary; 3: my_status.starred;
# 4: scores.achievable (NULL on older cards)

_SCORE_COLUMNS = ",\n  ".join(
    f"{f} INTEGER" if f in NULLABLE_SCORE_FIELDS else f"{f} INTEGER NOT NULL" for f in SCORE_FIELDS
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  source_id TEXT NOT NULL,
  title TEXT NOT NULL,
  year INTEGER,
  link TEXT NOT NULL,
  excerpt TEXT NOT NULL DEFAULT '',
  category TEXT,
  extra_json TEXT NOT NULL DEFAULT '{{}}',
  drop_reason TEXT,
  fetched_at TEXT NOT NULL,
  UNIQUE(source, source_id)
);
CREATE TABLE IF NOT EXISTS scores (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  {_SCORE_COLUMNS},
  cost_usd INTEGER,
  difficulty TEXT NOT NULL,
  payoff TEXT NOT NULL,
  why_it_died TEXT NOT NULL,
  what_changed TEXT NOT NULL DEFAULT '',
  why_line TEXT NOT NULL DEFAULT '',
  first_test TEXT NOT NULL DEFAULT '',
  physics_risk TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  obvious_combination INTEGER NOT NULL DEFAULT 0,
  evidence_json TEXT NOT NULL DEFAULT '{{}}',
  model TEXT NOT NULL DEFAULT '',
  prompt_version TEXT NOT NULL DEFAULT '',
  stage TEXT NOT NULL,
  scored_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scores_by_project ON scores(project_id, id);
CREATE INDEX IF NOT EXISTS projects_kept_by_year ON projects(year, source, id) WHERE drop_reason IS NULL;
CREATE TABLE IF NOT EXISTS my_status (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id),
  status TEXT NOT NULL,
  note TEXT,
  updated_at TEXT NOT NULL,
  starred INTEGER NOT NULL DEFAULT 0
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
"""

# Columns added after v1. connect() adds any that an existing database lacks (ALTER TABLE
# ADD COLUMN): data is never dropped or rewritten; old cards get NULL market and achievable, "" summary,
# old status rows get starred = 0 (then migrate_star() turns the old "starred" status into the flag).
MIGRATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "scores": (
        ("market", "INTEGER"),
        ("summary", "TEXT NOT NULL DEFAULT ''"),
        ("achievable", "INTEGER"),
    ),
    "my_status": (
        ("starred", "INTEGER NOT NULL DEFAULT 0"),
    ),
}

# The board-row keys, in the order the spec lists them. market may be None (old cards) and
# summary may be "" (old and code-only cards: displays fall back to the excerpt). starred is a bool.
BOARD_KEYS = (
    "id", "source", "source_label", "source_id", "title", "year", "link", "excerpt", "summary",
    "category", *SCORE_FIELDS, "cost_usd", "difficulty", "payoff", "why_it_died",
    "what_changed", "why_line", "first_test", "physics_risk", "obvious_combination",
    "evidence", "stage", "model", "status", "note", "starred", "needs",
)


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ----------------------------------------------------------------------------- connect


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open (and create if needed) the database. Default: findings/archived.db."""
    if path is None:
        path = config.db_path()
    if str(path) != ":memory:":
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    migrate(conn)
    migrate_star(conn)
    migrate_topics(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    return conn


def _missing_columns(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    out = []
    for table, columns in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        out.extend((table, name, decl) for name, decl in columns if name not in have)
    return out


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Bring a database made by older code up to the current schema, in place.

    Only adds columns (PRAGMA table_info, then ALTER TABLE ADD COLUMN); never drops or
    rewrites a row. Safe to run on every connect and from several connections at once
    (the check is repeated under a write lock). Returns the "table.column" names added.
    """
    if not _missing_columns(conn):
        return []
    added: list[str] = []
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table, name, decl in _missing_columns(conn):  # re-check: another connection may have won
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            added.append(f"{table}.{name}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return added


def migrate_star(conn: sqlite3.Connection) -> int:
    """Turn the old "starred" status (schema < 3) into the star flag: starred = 1, status "new".

    The note and updated_at are kept. Run after migrate() (it needs my_status.starred). Idempotent
    and safe on every connect: once converted no row matches, so it only reads. Returns the rows
    converted.
    """
    probe = "SELECT 1 FROM my_status WHERE status = ? LIMIT 1"
    if conn.execute(probe, (STAR_STATUS_ALIAS,)).fetchone() is None:
        return 0
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:  # the WHERE re-checks under the write lock: another connection may have won
        cur = conn.execute("UPDATE my_status SET starred = 1, status = 'new' WHERE status = ?",
                           (STAR_STATUS_ALIAS,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return cur.rowcount


# Records whose topic was split or renamed: (new source, new category or None to keep it, old source, WHERE on the old rows).
_TOPIC_MOVES = (
    ("astronomy", None, "skyplates", "1"),
    ("astronomy", "forgotten report", "physics", "category = 'astronomy' AND source_id LIKE 'osti:%'"),
    ("astronomy", "open question", "physics", "category = 'astronomy'"),
    ("physics", "forgotten report", "physics", "category = 'physics' AND source_id LIKE 'osti:%'"),
    ("languages", None, "ciphers", "category = 'script'"),
)


def migrate_topics(conn: sqlite3.Connection) -> int:
    """Move records made before astronomy and languages were topics of their own.

    Ids, scores, notes and stars stay with the record. Idempotent and safe on every connect: once
    moved no row matches, so it only reads. A record the new topic already has stays where it is.
    Returns the rows moved.
    """
    def waiting() -> bool:
        return any(conn.execute(f"SELECT 1 FROM projects WHERE source = ? AND {where} LIMIT 1", (old,)).fetchone()
                   for _, _, old, where in _TOPIC_MOVES)

    if not waiting():
        return 0
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        moved = 0
        for new, category, old, where in _TOPIC_MOVES:
            moved += conn.execute(
                f"UPDATE OR IGNORE projects SET source = ?, category = COALESCE(?, category) WHERE source = ? AND {where}",
                (new, category, old)).rowcount
        conn.execute("UPDATE OR IGNORE source_state SET source = 'astronomy' WHERE source = 'skyplates'")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return moved


# ----------------------------------------------------------------------------- helpers


def _loads(raw: str | None) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {}


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, sort_keys=True)


def _project_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["extra"] = _loads(d.pop("extra_json", None))
    return d


def _score_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["evidence"] = _loads(d.pop("evidence_json", None))
    d["obvious_combination"] = bool(d["obvious_combination"])
    return d


def record_from_project(project: dict[str, Any]) -> RawRecord:
    """Rebuild the RawRecord stored for a project (as returned by get_project)."""
    return RawRecord(
        source=project["source"],
        source_id=project["source_id"],
        title=project["title"],
        year=project["year"],
        link=project["link"],
        excerpt=project.get("excerpt") or "",
        category=project.get("category"),
        extra=dict(project.get("extra") or {}),
    )


# A dropped project keeps source, source_id, title, year, link, category, drop_reason and the
# approximate-year note (extra.year_approx / year_text); its excerpt is cleared and the rest of
# extra_json is cut. Nothing reads a dropped row's text again: re-seen records skip stages 0-1, and
# the drop decision is already stored in drop_reason.
LEAN_EXTRA_KEYS = ("year_approx", "year_text")


def lean_extra(extra: Any) -> dict[str, Any]:
    """The part of a dropped project's extra that is kept (LEAN_EXTRA_KEYS, short scalar values)."""
    if not isinstance(extra, dict):
        return {}
    out = {}
    for k in LEAN_EXTRA_KEYS:
        v = extra.get(k)
        if v is None or isinstance(v, (bool, int, float)) or (isinstance(v, str) and len(v) <= 80):
            if k in extra:
                out[k] = v
    return out


def _validate_record(rec: RawRecord) -> None:
    if rec.source not in SOURCES:
        raise ValueError(f"unknown source {rec.source!r}; expected one of {SOURCES}")
    if not isinstance(rec.source_id, str) or not rec.source_id.strip():
        raise ValueError("source_id must be a non-empty string from the real source")
    if not isinstance(rec.title, str) or not rec.title.strip():
        raise ValueError(f"{rec.source}:{rec.source_id}: title must be a non-empty string")
    if not isinstance(rec.link, str) or not rec.link.lower().startswith(("https://", "http://")):
        raise ValueError(f"{rec.source}:{rec.source_id}: link must be an http(s) URL, got {rec.link!r}")
    if rec.year is not None and (isinstance(rec.year, bool) or not isinstance(rec.year, int)):
        raise ValueError(f"{rec.source}:{rec.source_id}: year must be an int or None")


def _as_int(name: str, value: Any, lo: int | None = None, hi: int | None = None) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} must be a number, got {value!r}")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite, got {value!r}")
        value = int(round(value))
    if not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be an integer, got {value!r}") from exc
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ValueError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _choice(name: str, value: Any, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {allowed}, got {value!r}")
    return value


# ----------------------------------------------------------------------------- projects


def upsert_project(conn: sqlite3.Connection, rec: RawRecord, drop_reason: str | None = None) -> tuple[int, bool]:
    """Insert a real source record, or refresh the existing one. Returns (id, is_new).

    On a repeat sighting the row keeps its id and fetched_at; non-empty new values
    refresh title/year/link/category/excerpt, `extra` is merged, and a given
    drop_reason is recorded (an existing drop_reason is never cleared here).
    """
    _validate_record(rec)
    row = conn.execute(
        "SELECT id, extra_json, drop_reason FROM projects WHERE source = ? AND source_id = ?",
        (rec.source, rec.source_id),
    ).fetchone()
    if row is None:
        lean = drop_reason is not None  # a dropped record is stored lean: no excerpt, a few extra keys
        cur = conn.execute(
            "INSERT INTO projects (source, source_id, title, year, link, excerpt, category,"
            " extra_json, drop_reason, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (rec.source, rec.source_id, rec.title, rec.year, rec.link, "" if lean else (rec.excerpt or ""),
             rec.category, _dumps(lean_extra(rec.extra) if lean else (rec.extra or {})), drop_reason, now()),
        )
        conn.commit()
        return int(cur.lastrowid), True

    project_id = int(row["id"])
    merged = _loads(row["extra_json"])
    if not isinstance(merged, dict):
        merged = {}
    merged.update(rec.extra or {})
    if drop_reason is not None or row["drop_reason"] is not None:  # dropped: stays lean
        conn.execute(
            "UPDATE projects SET title = ?, year = COALESCE(?, year), link = ?, category = COALESCE(?, category),"
            " extra_json = ?, drop_reason = COALESCE(?, drop_reason) WHERE id = ?",
            (rec.title, rec.year, rec.link, rec.category, _dumps(lean_extra(merged)), drop_reason, project_id),
        )
        conn.commit()
        return project_id, False
    conn.execute(
        "UPDATE projects SET"
        " title = ?, year = COALESCE(?, year), link = ?,"
        " excerpt = CASE WHEN ? <> '' THEN ? ELSE excerpt END,"
        " category = COALESCE(?, category), extra_json = ?,"
        " drop_reason = COALESCE(?, drop_reason)"
        " WHERE id = ?",
        (rec.title, rec.year, rec.link, rec.excerpt or "", rec.excerpt or "",
         rec.category, _dumps(merged), drop_reason, project_id),
    )
    conn.commit()
    return project_id, False


def recheck_project(conn: sqlite3.Connection, project_id: int, rec: RawRecord, drop_reason: str | None) -> None:
    """Replace a stored record's drop decision with a new one (None: kept now) and refresh it."""
    _validate_record(rec)
    conn.execute("UPDATE projects SET drop_reason = NULL WHERE id = ?", (project_id,))
    upsert_project(conn, rec, drop_reason=drop_reason)  # same transaction; commits


def set_drop_reason(conn: sqlite3.Connection, project_id: int, reason: str) -> None:
    """Mark a stored project as dropped (junk). It stays in the database."""
    if not reason:
        raise ValueError("drop reason must be non-empty")
    row = conn.execute("SELECT extra_json FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise KeyError(f"no project with id {project_id}")
    conn.execute("UPDATE projects SET drop_reason = ?, excerpt = '', extra_json = ? WHERE id = ?",
                 (reason, _dumps(lean_extra(_loads(row["extra_json"]))), project_id))
    conn.commit()


def compact(conn: sqlite3.Connection, *, vacuum: bool = True) -> dict[str, int]:
    """Make every dropped project lean (clear its excerpt, trim extra_json to lean_extra) and
    VACUUM the file. Code only, no model or network. Kept projects and scorecards are untouched.
    Returns {"dropped": rows seen, "trimmed": rows changed, "bytes_before", "bytes_after"}."""
    conn.commit()
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    if path:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # sizes below are the main file's
    size = (lambda: Path(path).stat().st_size if path else 0)
    before = size()
    seen = trimmed = 0
    last = 0
    while True:
        rows = conn.execute(
            "SELECT id, excerpt, extra_json FROM projects WHERE drop_reason IS NOT NULL AND id > ?"
            " ORDER BY id LIMIT 5000", (last,)).fetchall()
        if not rows:
            break
        for r in rows:
            seen += 1
            lean = _dumps(lean_extra(_loads(r["extra_json"])))
            if r["excerpt"] or lean != r["extra_json"]:
                conn.execute("UPDATE projects SET excerpt = '', extra_json = ? WHERE id = ?", (lean, r["id"]))
                trimmed += 1
        last = rows[-1]["id"]
        conn.commit()
    if vacuum:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # the vacuumed pages are in the WAL until now
    return {"dropped": seen, "trimmed": trimmed, "bytes_before": before, "bytes_after": size()}


def get_project(conn: sqlite3.Connection, project_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    return _project_dict(row) if row else None


def find_project(conn: sqlite3.Connection, source: str, source_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM projects WHERE source = ? AND source_id = ?", (source, source_id)
    ).fetchone()
    return _project_dict(row) if row else None


def _stable_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _priority(value: Any) -> float:
    """A queue priority as a number; anything unreadable counts as 0 (never a crash)."""
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return f if math.isfinite(f) else 0.0


def queue_order(rows: list[dict[str, Any]]) -> list[int]:
    """Project ids of ONE source's waiting rows in the order they should be scored.

    Rows carrying a queue key (extra.queue_bucket, extra.queue_priority; patents get one at
    ingest) are served round-robin over their buckets, buckets in sorted order, each bucket by
    priority descending then sha256(source_id). Rows without a key keep project-id order and come
    first in the same cycle as a bucket of their own. Deterministic: no clock, no randomness.
    rows: dicts with id, source_id, bucket (str|None), priority (number|None)."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        buckets.setdefault(r["bucket"] if r.get("bucket") else "", []).append(r)
    for key, items in buckets.items():
        if key:
            items.sort(key=lambda r: (-_priority(r.get("priority")), _stable_hash(str(r["source_id"])), r["id"]))
        else:
            items.sort(key=lambda r: r["id"])
    queues = [buckets[k] for k in sorted(buckets)]
    out: list[int] = []
    depth = 0
    while True:
        took = False
        for q in queues:
            if depth < len(q):
                out.append(q[depth]["id"])
                took = True
        if not took:
            return out
        depth += 1


def interleave(per_source: dict[str, list[int]]) -> list[int]:
    """Round-robin across sources (SOURCES order, then name): one per source per cycle."""
    order = [s for s in SOURCES if s in per_source] + sorted(s for s in per_source if s not in SOURCES)
    out: list[int] = []
    depth = 0
    while True:
        took = False
        for s in order:
            if depth < len(per_source[s]):
                out.append(per_source[s][depth])
                took = True
        if not took:
            return out
        depth += 1


def projects_to_score(
    conn: sqlite3.Connection, prompt_version: str | Collection[str], limit: int, source: str | None = None,
    *, unscored_only: bool = False, first_ids: Collection[int] = (),
) -> list[dict]:
    """Non-dropped projects whose newest card is missing or has another prompt_version.

    prompt_version may be one version or several (cards of any listed version are current).
    Projects the user marked skipped/dead are not worth a call and are left out.
    unscored_only=True: only projects with no card at all.

    Order: the ids in first_ids (what this run just kept) come first, by id; then the backlog.
    One source: its own queue order (queue_order: patents spread over category and 5-year
    buckets in priority order, the rest oldest first). No source: those per-source queues
    interleaved round-robin, so one big source cannot starve the others."""
    if limit is None or limit <= 0:
        return []
    versions = [prompt_version] if isinstance(prompt_version, str) else list(prompt_version)
    hidden = ",".join("?" for _ in HIDDEN_STATUSES)
    sql = (
        "SELECT p.id AS id, p.source AS source, p.source_id AS source_id,"
        " json_extract(p.extra_json, '$.queue_bucket') AS bucket,"
        " json_extract(p.extra_json, '$.queue_priority') AS priority FROM projects p"
        " LEFT JOIN my_status ms ON ms.project_id = p.id"
        " LEFT JOIN scores s ON s.id = (SELECT MAX(id) FROM scores WHERE project_id = p.id)"
        " WHERE p.drop_reason IS NULL"
        f" AND (ms.status IS NULL OR ms.status NOT IN ({hidden}))"
        f" AND (s.id IS NULL OR s.prompt_version NOT IN ({','.join('?' for _ in versions)}))"
    )
    if unscored_only:
        sql += " AND s.id IS NULL"
    params: list[Any] = [*HIDDEN_STATUSES, *versions]
    if source is not None:
        sql += " AND p.source = ?"
        params.append(source)
    sql += " ORDER BY p.id"
    waiting = [dict(r) for r in conn.execute(sql, params).fetchall()]
    first = set(first_ids or ())
    head = [r["id"] for r in waiting if r["id"] in first]
    per_source: dict[str, list[dict[str, Any]]] = {}
    for r in waiting:
        if r["id"] not in first:
            per_source.setdefault(r["source"], []).append(r)
    ordered = head + interleave({src: queue_order(rows) for src, rows in per_source.items()})
    ids = ordered[: int(limit)]
    if not ids:
        return []
    out: dict[int, dict] = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute(f"SELECT * FROM projects WHERE id IN ({','.join('?' for _ in chunk)})", chunk):
            out[int(r["id"])] = _project_dict(r)
    return [out[i] for i in ids]


# ----------------------------------------------------------------------------- scores


def save_score(conn: sqlite3.Connection, card: ScoreCard) -> int:
    """Append a scorecard (old cards are kept; the newest wins). Returns its id."""
    if conn.execute("SELECT 1 FROM projects WHERE id = ?", (card.project_id,)).fetchone() is None:
        raise KeyError(f"no project with id {card.project_id}")
    data = asdict(card)
    subs = [None if f in NULLABLE_SCORE_FIELDS and data[f] is None else _as_int(f, data[f], 0, 100)
            for f in SCORE_FIELDS]
    cost = None if data["cost_usd"] is None else _as_int("cost_usd", data["cost_usd"], 0, None)
    difficulty = _choice("difficulty", data["difficulty"], DIFFICULTY)
    payoff = _choice("payoff", data["payoff"], PAYOFF)
    why_died = _choice("why_it_died", data["why_it_died"], WHY_DIED)
    stage = _choice("stage", data["stage"], STAGES)
    texts = [str(data[k] or "") for k in ("what_changed", "why_line", "first_test", "physics_risk", "summary")]
    cols = [*SCORE_FIELDS, "cost_usd", "difficulty", "payoff", "why_it_died", "what_changed",
            "why_line", "first_test", "physics_risk", "summary", "obvious_combination", "evidence_json",
            "model", "prompt_version", "stage", "scored_at"]
    values = [*subs, cost, difficulty, payoff, why_died, *texts,
              1 if data["obvious_combination"] else 0, _dumps(data["evidence"] or {}),
              str(data["model"] or ""), str(data["prompt_version"] or ""), stage, now()]
    cur = conn.execute(
        f"INSERT INTO scores (project_id, {', '.join(cols)}) VALUES (?, {', '.join('?' for _ in cols)})",
        [card.project_id, *values],
    )
    conn.commit()
    return int(cur.lastrowid)


def latest_score(conn: sqlite3.Connection, project_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM scores WHERE project_id = ? ORDER BY id DESC LIMIT 1", (project_id,)
    ).fetchone()
    return _score_dict(row) if row else None


def score_history(conn: sqlite3.Connection, project_id: int) -> list[dict]:
    """Every card for a project, oldest first."""
    rows = conn.execute("SELECT * FROM scores WHERE project_id = ? ORDER BY id", (project_id,))
    return [_score_dict(r) for r in rows.fetchall()]


# ----------------------------------------------------------------------------- board


def board(conn: sqlite3.Connection, include_hidden: bool = False, starred_only: bool = False) -> list[dict]:
    """One row per non-dropped project with a scorecard (newest card), by project id.
    starred_only=True keeps only starred projects (hidden ones still need include_hidden)."""
    sql = (
        "SELECT p.id AS id, p.source, p.source_id, p.title, p.year, p.link, p.excerpt,"
        " p.category, s.*, ms.status AS my_status, ms.note AS my_note, ms.starred AS my_starred"
        " FROM projects p"
        " JOIN scores s ON s.id = (SELECT MAX(id) FROM scores WHERE project_id = p.id)"
        " LEFT JOIN my_status ms ON ms.project_id = p.id"
        " WHERE p.drop_reason IS NULL"
    )
    params: list[Any] = []
    if not include_hidden:
        sql += f" AND (ms.status IS NULL OR ms.status NOT IN ({','.join('?' for _ in HIDDEN_STATUSES)}))"
        params.extend(HIDDEN_STATUSES)
    if starred_only:
        sql += " AND ms.starred = 1"
    sql += " ORDER BY p.id"
    out = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d["id"] = r["project_id"]  # s.* shadows p.id with the score id; use the project id
        d["source_label"] = SOURCE_LABELS.get(d["source"], d["source"].upper())
        d["evidence"] = _loads(d.get("evidence_json"))
        d["obvious_combination"] = bool(d["obvious_combination"])
        d["status"] = d.get("my_status") or "new"
        d["note"] = d.get("my_note")
        d["starred"] = bool(d.get("my_starred"))
        d["summary"] = d.get("summary") or ""
        d["needs"] = needs(d)
        out.append({k: d.get(k) for k in BOARD_KEYS})
    return out


def year_notes(conn: sqlite3.Connection) -> dict[int, dict]:
    """{project id: {"year_approx": True, "year_text": ...}} for projects whose stored year is
    approximate (a source that dates a record "18th century" stores its first year and sets
    extra.year_approx). Board rows keep the spec keys; displays add "c." from this."""
    out: dict[int, dict] = {}
    rows = conn.execute(
        "SELECT id, extra_json FROM projects WHERE year IS NOT NULL AND extra_json LIKE '%year_approx%'"
    ).fetchall()
    for r in rows:
        note = year_note(r["extra_json"])
        if note:
            out[int(r["id"])] = note
    return out


def year_note(extra_json: str | None) -> dict:
    """The year_approx / year_text pair of one record's extra_json, or {}."""
    extra = _loads(extra_json)
    if not isinstance(extra, dict) or extra.get("year_approx") is not True:
        return {}
    text = extra.get("year_text")
    return {"year_approx": True,
            "year_text": str(text) if isinstance(text, (str, int)) and str(text).strip() else None}


def count_unscored(conn: sqlite3.Connection) -> int:
    """Non-dropped projects with no scorecard yet (skipped/dead ones are not waiting)."""
    hidden = ",".join("?" for _ in HIDDEN_STATUSES)
    return int(conn.execute(
        "SELECT COUNT(*) FROM projects p LEFT JOIN my_status ms ON ms.project_id = p.id"
        " WHERE p.drop_reason IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.project_id = p.id)"
        f" AND (ms.status IS NULL OR ms.status NOT IN ({hidden}))",
        HIDDEN_STATUSES,
    ).fetchone()[0])


# ----------------------------------------------------------------------------- status


def _require_project(conn: sqlite3.Connection, project_id: int) -> None:
    if conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
        raise KeyError(f"no project with id {project_id}")


def set_status(conn: sqlite3.Connection, project_id: int, status: str, note: str | None = None) -> None:
    """Set my status for a project. note=None keeps the existing note; "" clears it.

    status "starred" (models.STAR_STATUS_ALIAS, a status before schema 3) is an alias: it stars
    the project and leaves its status unchanged ("new" if it had none); a given note still applies.
    """
    star = status == STAR_STATUS_ALIAS
    if not star:
        _choice("status", status, STATUSES)
    _require_project(conn, project_id)
    sets = ["starred = 1" if star else "status = excluded.status", "updated_at = excluded.updated_at"]
    if note is not None:
        sets.append("note = excluded.note")
    conn.execute(
        "INSERT INTO my_status (project_id, status, note, updated_at, starred) VALUES (?, ?, ?, ?, ?)"
        f" ON CONFLICT(project_id) DO UPDATE SET {', '.join(sets)}",
        (project_id, "new" if star else status, note or None, now(), 1 if star else 0),
    )
    conn.commit()


def set_star(conn: sqlite3.Connection, project_id: int, starred: bool) -> None:
    """Star or unstar a project. Its status and note stay; a project with no status row gets
    one with status "new". KeyError for an unknown id."""
    if not isinstance(starred, bool):
        raise ValueError(f"starred must be true or false, got {starred!r}")
    _require_project(conn, project_id)
    conn.execute(
        "INSERT INTO my_status (project_id, status, note, updated_at, starred) VALUES (?, 'new', NULL, ?, ?)"
        " ON CONFLICT(project_id) DO UPDATE SET starred = excluded.starred, updated_at = excluded.updated_at",
        (project_id, now(), 1 if starred else 0),
    )
    conn.commit()


def get_status(conn: sqlite3.Connection, project_id: int) -> dict:
    """{"status", "note", "starred"} for a project ("new", None, False when it has no status row)."""
    row = conn.execute("SELECT status, note, starred FROM my_status WHERE project_id = ?",
                       (project_id,)).fetchone()
    if row is None:
        return {"status": "new", "note": None, "starred": False}
    return {"status": row["status"], "note": row["note"], "starred": bool(row["starred"])}


# ----------------------------------------------------------------------------- source state


def get_source_state(conn: sqlite3.Connection, source: str) -> dict:
    row = conn.execute("SELECT state_json FROM source_state WHERE source = ?", (source,)).fetchone()
    state = _loads(row["state_json"]) if row else {}
    return state if isinstance(state, dict) else {}


def set_source_state(conn: sqlite3.Connection, source: str, state: dict) -> None:
    conn.execute(
        "INSERT INTO source_state (source, state_json, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(source) DO UPDATE SET state_json = excluded.state_json,"
        " updated_at = excluded.updated_at",
        (source, _dumps(state or {}), now()),
    )
    conn.commit()


# ----------------------------------------------------------------------------- runs


def start_run(conn: sqlite3.Connection, command: str, max_calls: int) -> int:
    cur = conn.execute(
        "INSERT INTO runs (started_at, command, max_calls, calls_used) VALUES (?, ?, ?, 0)",
        (now(), command, int(max_calls)),
    )
    conn.commit()
    return int(cur.lastrowid)


def add_calls(conn: sqlite3.Connection, run_id: int, n: int = 1) -> int:
    """Record n LLM calls against a run. Returns the calls used so far."""
    cur = conn.execute("UPDATE runs SET calls_used = calls_used + ? WHERE id = ?", (int(n), run_id))
    if cur.rowcount == 0:
        raise KeyError(f"no run with id {run_id}")
    conn.commit()
    return int(conn.execute("SELECT calls_used FROM runs WHERE id = ?", (run_id,)).fetchone()[0])


def get_run(conn: sqlite3.Connection, run_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return dict(row) if row else None


def finish_run(conn: sqlite3.Connection, run_id: int, notes: str | None = None) -> None:
    conn.execute("UPDATE runs SET notes = ? WHERE id = ?", (notes, run_id))
    conn.commit()


# ----------------------------------------------------------------------------- counts


def counts(conn: sqlite3.Connection) -> dict:
    """scanned = all projects, dropped = junk, scored = non-dropped with a card,
    ranked = rows on the visible board (scored, not skipped/dead)."""
    scanned = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    dropped = conn.execute("SELECT COUNT(*) FROM projects WHERE drop_reason IS NOT NULL").fetchone()[0]
    scored = conn.execute(
        "SELECT COUNT(*) FROM projects p WHERE p.drop_reason IS NULL"
        " AND EXISTS (SELECT 1 FROM scores s WHERE s.project_id = p.id)"
    ).fetchone()[0]
    hidden = ",".join("?" for _ in HIDDEN_STATUSES)
    ranked = conn.execute(
        "SELECT COUNT(*) FROM projects p LEFT JOIN my_status ms ON ms.project_id = p.id"
        " WHERE p.drop_reason IS NULL"
        " AND EXISTS (SELECT 1 FROM scores s WHERE s.project_id = p.id)"
        f" AND (ms.status IS NULL OR ms.status NOT IN ({hidden}))",
        HIDDEN_STATUSES,
    ).fetchone()[0]
    return {"scanned": scanned, "dropped": dropped, "scored": scored, "ranked": ranked}
