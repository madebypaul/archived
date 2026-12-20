"""The pipeline stages and the run_* entry points used by the CLI and the server.

    stage 0  code      source.prefilter + global physics gate -> drop with reason (free)
    stage 1  ollama    optional "is this junk?" for borderline records, only if OLLAMA_URL answers
    stage 2  llm       one scorecard per record (or a code-only card with ARCHIVED_SCORER=none)
    stage 3  verified  `archived verify`: web-checks the current top N, writes a new card

Every run gets a row in `runs`; every model call is recorded there BEFORE it is made
and the run stops making calls at --max-calls (all stages share one budget).
Nothing re-runs: re-seen records skip stages 0-1 (unless the rule that dropped them has been
relaxed since: source.outdated_drop), and stage 2 only takes records
whose newest card lacks an accepted prompt version (ACCEPTED_PROMPT_VERSIONS: the current one
and the previous, so adding a field never re-scores the whole board; `score --top N` does the top).

Stage 2 works through a queue so nothing is starved: find-more and import spend their calls
on the records they just kept FIRST, then the backlog of records with no card yet (one source:
its queue order, patents spread over category/5-year buckets; no source: sources interleaved
round-robin, see db.projects_to_score). `score` also re-scores outdated cards.
A record the model refused, or whose output stayed invalid, gets a failure marker
(the `_pipeline` state row, keyed to PROMPT_VERSION + model): it goes to the back of
the queue and, refused once or invalid MAX_SCORE_ATTEMPTS times, is skipped until the
prompt version or the model changes. A re-scored record keeps its web verification.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import fields as dc_fields
from pathlib import Path
from typing import Any, Callable

from archived import config, db, ranking
from archived.models import BY_NAME_ONLY, PAYOFF, RawRecord, ScoreCard
from archived.pipeline import scorers as S
from archived.pipeline.budget import Budget
from archived.pipeline.gate import is_borderline, physics_gate, soft_physics_flags
from archived.pipeline.prompts import (
    ACCEPTED_PROMPT_VERSIONS, CODE_VERSION, JUNK_SCHEMA, JUNK_SYSTEM, JUNK_VERSION, PROMPT_VERSION, SCORE_SCHEMA, SCORE_SYSTEM,
    VERIFY_FIELDS, VERIFY_SYSTEM, VERIFY_TOOL, VERIFY_VERSION, junk_user_message, score_user_message,
    verify_user_message,
)
from archived.pipeline.validate import InvalidOutput, clean_line, validate_junk, validate_scorecard, validate_verify
from archived.sources.base import Source, SourceUnavailable

log = logging.getLogger("archived.pipeline")

Progress = Callable[[dict], None] | None

BATCH_THRESHOLD = 100  # more records than this in one score pass -> Message Batches (api only)
PIPELINE_STATE = "_pipeline"  # source_state row holding pending batches
MAX_FAILS_IN_A_ROW = 3  # stop a stage when the backend keeps failing (network down, quota...)
MAX_SCORE_ATTEMPTS = 3  # runs in a row with invalid output before a record is skipped
SCORE_FAILURES = "score_failures"  # key in the _pipeline state row
ALL = 1_000_000


# ============================================================================ sources


def get_source(name: str) -> Source:
    from archived.sources import get_source as _get

    try:
        return _get(name)
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("archived.sources."):
            raise SourceUnavailable(f"the {name} source is not built yet (archived/sources/{name}.py)") from exc
        raise


def all_sources() -> list[Source]:
    from archived.sources import all_sources as _all

    return _all()


class _NullSource(Source):
    """Stand-in when a stored record's source module is not installed."""

    def fetch(self, limit, state):  # pragma: no cover - never fetched
        return [], state

    def import_file(self, path):  # pragma: no cover
        return []

    def prefilter(self, rec):  # pragma: no cover
        return True, "no source module"


def _source_for(name: str, cache: dict[str, Source]) -> Source:
    if name not in cache:
        try:
            cache[name] = get_source(name)
        except Exception as exc:
            log.warning("source %s not available for scoring context (%s); scoring without it", name, exc)
            src = _NullSource()
            src.name = name
            cache[name] = src
    return cache[name]


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return {}


def _signals(src: Source, rec: RawRecord) -> dict[str, Any]:
    try:
        s = src.code_signals(rec) or {}
    except Exception as exc:
        log.warning("%s:%s code_signals failed: %s", rec.source, rec.source_id, exc)
        return {}
    s = _jsonable(s)
    return s if isinstance(s, dict) else {}


def _guidance(src: Source, rec: RawRecord) -> str:
    try:
        return str(src.scoring_context(rec) or "")[:4000]
    except Exception as exc:
        log.warning("%s:%s scoring_context failed: %s", rec.source, rec.source_id, exc)
        return ""


def _default_payoff(src: Source, rec: RawRecord) -> str:
    try:
        p = src.default_payoff(rec)
    except Exception:
        p = "build"
    return p if p in PAYOFF else "build"


# ============================================================================ helpers


def _summary(command: str, budget: Budget, scorer: str, **extra: Any) -> dict[str, Any]:
    s: dict[str, Any] = {"command": command, "scorer": scorer}
    s.update(extra)
    s.update({"calls_used": 0, "max_calls": budget.max_calls, "run_id": budget.run_id})
    return s


def _bump(summary: dict, key: str, n: int = 1) -> None:
    summary[key] = summary.get(key, 0) + n


def _note_error(summary: dict, msg: str) -> None:
    _bump(summary, "errors")
    summary["last_error"] = clean_line(msg, 300)


def _emit(progress: Progress, summary: dict, budget: Budget) -> None:
    summary["calls_used"] = budget.used
    if progress is not None:
        try:
            progress(dict(summary))
        except Exception:  # a broken progress hook must never stop a run
            log.debug("progress callback failed", exc_info=True)


def _finish(summary: dict, budget: Budget) -> dict:
    summary["calls_used"] = budget.used
    try:
        budget.finish(json.dumps(summary, default=str, sort_keys=True))
    except sqlite3.Error:  # pragma: no cover
        log.warning("could not write run notes", exc_info=True)
    return summary


def _scorer_label() -> str:
    try:
        return S.scorer_name()
    except ValueError:
        return "invalid"


class CallFailed(RuntimeError):
    def __init__(self, message: str, transport: bool):
        super().__init__(message)
        self.transport = transport


def _call_validated(backend: Any, system: str, user: str, schema: dict, validator: Callable[[Any], Any],
                    budget: Budget, attempts: int = 2) -> tuple[Any, S.ModelReply]:
    """One model call + validation; invalid output or a failed call is retried once."""
    last: Exception | None = None
    for attempt in range(attempts):
        if not budget.take():
            if last is not None:
                raise CallFailed(f"{last} (no calls left to retry)", isinstance(last, S.ScorerError))
            raise S.BudgetExhausted("max-calls reached")
        try:
            reply = backend.complete_json(system, user, schema)
            return validator(reply.data), reply
        except S.Refused:
            raise
        except (S.ScorerError, InvalidOutput) as exc:
            last = exc
            if attempt + 1 < attempts:
                log.info("retrying after: %s", exc)
    raise CallFailed(str(last), isinstance(last, S.ScorerError))


def _card(project_id: int, f: dict[str, Any], *, model: str, stage: str, prompt_version: str,
          evidence: dict[str, Any]) -> ScoreCard:
    return ScoreCard(
        project_id=project_id,
        solvable_now=f["solvable_now"], proof=f["proof"], payout=f["payout"], ownable=f["ownable"],
        recognition=f["recognition"], impact=f["impact"], crowded=f["crowded"], cost_usd=f["cost_usd"],
        difficulty=f["difficulty"], payoff=f["payoff"], why_it_died=f["why_it_died"],
        what_changed=f["what_changed"], why_line=f["why_line"], first_test=f["first_test"],
        physics_risk=f["physics_risk"], obvious_combination=bool(f["obvious_combination"]),
        market=f["market"], achievable=f.get("achievable"), summary=f.get("summary") or "",
        evidence=evidence, model=model, prompt_version=prompt_version, stage=stage,
    )


# ============================================================================ stages 0 + 1


def _ingest(conn: sqlite3.Connection, src: Source, records: list[RawRecord], budget: Budget,
            summary: dict, progress: Progress) -> tuple[list[int], dict[int, dict]]:
    """Store records; stage 0 (+ stage 1) on NEW ones. Returns (kept new ids, junk-check notes)."""
    kept: list[tuple[int, RawRecord, str]] = []
    for rec in records:
        if not isinstance(rec, RawRecord) or rec.source != src.name:
            _note_error(summary, f"{src.name}: skipped a record that is not a {src.name} RawRecord")
            continue
        _bump(summary, "fetched")
        try:
            old = db.find_project(conn, rec.source, rec.source_id)
            recheck = bool(old and old["drop_reason"] and src.outdated_drop(rec, old["drop_reason"]))
            if old is not None and not recheck:
                db.upsert_project(conn, rec)  # refresh; stages 0-1 never re-run
                _bump(summary, "seen_before")
                continue
            try:
                keep, reason = src.prefilter(rec)
                reason = str(reason or "")
            except Exception as exc:
                keep, reason = True, f"prefilter error: {exc}"
                log.warning("%s:%s prefilter failed: %s (kept)", rec.source, rec.source_id, exc)
            drop_reason = None
            if not keep:
                drop_reason = clean_line(f"prefilter: {reason or 'dropped by source rules'}", 300)
            else:
                ok, why = physics_gate(rec)
                if not ok:
                    drop_reason = why
            if recheck:
                pid = int(old["id"])
                db.recheck_project(conn, pid, rec, drop_reason)
            else:
                pid, _ = db.upsert_project(conn, rec, drop_reason=drop_reason)
        except ValueError as exc:  # db refuses records without real ids/links
            _note_error(summary, f"{rec.source}:{getattr(rec, 'source_id', '?')}: {exc}")
            continue
        _bump(summary, "rechecked" if recheck else "new")
        if drop_reason:
            _bump(summary, "dropped")
        else:
            kept.append((pid, rec, reason))
    _emit(progress, summary, budget)
    return _junk_check(conn, kept, budget, summary)


def _junk_check(conn: sqlite3.Connection, kept: list[tuple[int, RawRecord, str]], budget: Budget,
                summary: dict) -> tuple[list[int], dict[int, dict]]:
    notes: dict[int, dict] = {}
    borderline = [(pid, rec, why) for pid, rec, reason in kept for b, why in [is_borderline(rec, reason)] if b]
    if not borderline:
        return [pid for pid, _, _ in kept], notes
    checker = S.get_junk_checker()
    if checker is None:
        return [pid for pid, _, _ in kept], notes
    dropped: set[int] = set()
    for i, (pid, rec, why) in enumerate(borderline):
        try:
            (junk, reason), reply = _call_validated(checker, JUNK_SYSTEM, junk_user_message(rec, why),
                                                    JUNK_SCHEMA, validate_junk, budget)
        except S.BudgetExhausted:
            _bump(summary, "junk_check_skipped", len(borderline) - i)
            break
        except S.ScorerUnavailable as exc:
            log.warning("stage-1 junk check off for this run: %s", exc)
            break
        except (CallFailed, S.Refused) as exc:
            log.warning("junk check failed for %s:%s (kept): %s", rec.source, rec.source_id, exc)
            _bump(summary, "junk_checked")
            continue
        _bump(summary, "junk_checked")
        if junk:
            db.set_drop_reason(conn, pid, clean_line(f"ollama junk check: {reason}", 300))
            dropped.add(pid)
            _bump(summary, "dropped")
            _bump(summary, "junk_dropped")
        else:
            notes[pid] = {"borderline": why, "verdict": "not junk", "reason": reason,
                          "model": reply.model, "version": JUNK_VERSION}
    return [pid for pid, _, _ in kept if pid not in dropped], notes


# ============================================================================ stage 2


def _batch_enabled() -> bool:
    return (config.env("ARCHIVED_BATCH", "auto") or "auto").strip().lower() not in ("0", "off", "no", "false")


def _pending_batches(conn: sqlite3.Connection) -> list[dict]:
    state = db.get_source_state(conn, PIPELINE_STATE)
    pending = state.get("pending_batches")
    return [b for b in pending if isinstance(b, dict) and b.get("id")] if isinstance(pending, list) else []


def _set_pending_batches(conn: sqlite3.Connection, batches: list[dict]) -> None:
    state = db.get_source_state(conn, PIPELINE_STATE)
    state["pending_batches"] = batches
    db.set_source_state(conn, PIPELINE_STATE, state)


def _pending_project_ids(conn: sqlite3.Connection) -> set[int]:
    ids: set[int] = set()
    for b in _pending_batches(conn):
        for item in (b.get("items") or {}).values():
            if isinstance(item, dict) and isinstance(item.get("project_id"), int):
                ids.add(item["project_id"])
    return ids


def _failures(conn: sqlite3.Connection) -> dict[str, dict]:
    f = db.get_source_state(conn, PIPELINE_STATE).get(SCORE_FAILURES)
    return {k: v for k, v in f.items() if isinstance(v, dict)} if isinstance(f, dict) else {}


def _set_failures(conn: sqlite3.Connection, failures: dict[str, dict]) -> None:
    state = db.get_source_state(conn, PIPELINE_STATE)
    # markers for an older prompt version are void: drop them while writing
    state[SCORE_FAILURES] = {k: v for k, v in failures.items() if v.get("prompt_version") == PROMPT_VERSION}
    db.set_source_state(conn, PIPELINE_STATE, state)


def _note_failure(conn: sqlite3.Connection, project_id: int, kind: str, error: Any, model: str) -> None:
    """kind: "refused" (skip from now on), "invalid" (skip after MAX_SCORE_ATTEMPTS), "error" (defer)."""
    failures = _failures(conn)
    key = str(project_id)
    prev = failures.get(key) or {}
    same = prev.get("prompt_version") == PROMPT_VERSION and prev.get("model") == model
    failures[key] = {"prompt_version": PROMPT_VERSION, "model": model, "kind": kind,
                     "attempts": (int(prev.get("attempts") or 0) if same else 0) + 1,
                     "last_error": clean_line(error, 200), "at": db.now()}
    _set_failures(conn, failures)


def _clear_failure(conn: sqlite3.Connection, project_id: int) -> None:
    failures = _failures(conn)
    if failures.pop(str(project_id), None) is not None:
        _set_failures(conn, failures)


def _failure_verdict(marker: dict | None, model: str) -> str:
    """"ok" (no current marker), "defer" (try after everything else) or "skip"."""
    if not marker or marker.get("prompt_version") != PROMPT_VERSION or marker.get("model") != model:
        return "ok"
    if marker.get("kind") == "refused":
        return "skip"
    if marker.get("kind") == "invalid" and int(marker.get("attempts") or 0) >= MAX_SCORE_ATTEMPTS:
        return "skip"
    return "defer"


def _score_queue(conn: sqlite3.Connection, backend: Any, want: int, source: str | None,
                 unscored_only: bool, first_ids: Any = ()) -> tuple[list[dict], dict[str, Any]]:
    """Up to `want` records for stage 2: the ids this run just kept first (first_ids), then the
    backlog (one source: its queue order; all sources: round-robin across them, see
    db.projects_to_score); records that failed before last, refused / repeatedly invalid ones
    skipped, records waiting in a Message Batch left out."""
    pending = _pending_project_ids(conn)
    failures = _failures(conn)
    model = str(getattr(backend, "model", "") or "")
    window = max(0, want) + len(pending) + len(failures) + 1
    fresh: list[dict] = []
    deferred: list[dict] = []
    skipped = 0
    for p in db.projects_to_score(conn, ACCEPTED_PROMPT_VERSIONS, window, source, unscored_only=unscored_only,
                                  first_ids=first_ids):
        if p["id"] in pending:
            continue
        verdict = _failure_verdict(failures.get(str(p["id"])), model)
        if verdict == "skip":
            skipped += 1
        else:
            (deferred if verdict == "defer" else fresh).append(p)
    queue = fresh + deferred
    info: dict[str, Any] = {"more_waiting": len(queue) > want}
    if skipped:
        info["skipped_after_failures"] = skipped
    return queue[: max(0, want)], info


def _unscored_for_code(conn: sqlite3.Connection, source: str | None) -> list[dict]:
    """Code-only scoring (free): every record with no card at all."""
    return db.projects_to_score(conn, CODE_VERSION, ALL, source, unscored_only=True)


def _keep_verification(conn: sqlite3.Connection, card: ScoreCard) -> ScoreCard:
    """A new scorecard for a record whose newest card is web-verified keeps the verified
    fields (crowded, recognition, payout, ownable, difficulty) and the verify evidence,
    so re-scoring never undoes a verification or makes `verify` pay for it again."""
    latest = db.latest_score(conn, card.project_id)
    if not latest or latest.get("stage") != "verified":
        return card
    old_ev = latest.get("evidence") or {}
    ver = old_ev.get("verify")
    if not isinstance(ver, dict):
        return card
    for f in VERIFY_FIELDS:
        setattr(card, f, latest[f])
    card.difficulty = latest["difficulty"]
    reasons = dict(card.evidence.get("reasons") or {})
    old_reasons = old_ev.get("reasons") if isinstance(old_ev.get("reasons"), dict) else {}
    for f in (*VERIFY_FIELDS, "difficulty"):
        if isinstance(old_reasons.get(f), str):
            reasons[f] = old_reasons[f]
    card.evidence = {**card.evidence, "reasons": reasons, "verify": {**ver, "kept_after_rescore": True}}
    card.stage = "verified"
    return card


def _save_scored(conn: sqlite3.Connection, card: ScoreCard) -> None:
    db.save_score(conn, _keep_verification(conn, card))
    _clear_failure(conn, card.project_id)


def _evidence(fields: dict, signals: dict, scorer: str, flags: list[str], extra: dict | None,
              meta: dict | None = None) -> dict:
    ev: dict[str, Any] = {"reasons": fields["reasons"], "code_signals": signals, "scorer": scorer}
    if flags:
        ev["physics_flags"] = flags
    if extra:
        ev["junk_check"] = extra
    if meta:
        ev["call"] = _jsonable(meta)
    return ev


def _prepare(conn: sqlite3.Connection, project: dict, cache: dict[str, Source]) -> tuple[RawRecord, Source, dict, list[str], str]:
    rec = db.record_from_project(project)
    src = _source_for(project["source"], cache)
    signals = _signals(src, rec)
    flags = soft_physics_flags(rec)
    user = score_user_message(rec, signals, _guidance(src, rec), flags)
    return rec, src, signals, flags, user


def _score_projects(conn: sqlite3.Connection, projects: list[dict], budget: Budget, summary: dict,
                    progress: Progress, notes: dict[int, dict] | None = None, backend: Any = "config") -> None:
    notes = notes or {}
    if backend == "config":
        backend = S.get_scorer()
    cache: dict[str, Source] = {}
    if backend is None:
        _code_score(conn, projects, summary, cache, notes)
        _emit(progress, summary, budget)
        return
    n_batch = min(len(projects), budget.remaining)
    if (isinstance(backend, S.ApiBackend) and n_batch > BATCH_THRESHOLD and _batch_enabled()):
        rest = _batch_score(conn, backend, projects[:n_batch], budget, summary, cache, notes)
        if rest:
            _bump(summary, "not_scored", rest)
        if len(projects) > n_batch:
            _bump(summary, "not_scored", len(projects) - n_batch)
        _emit(progress, summary, budget)
        return
    fails = 0
    model = str(getattr(backend, "model", "") or "")
    for i, project in enumerate(projects):
        rec, src, signals, flags, user = _prepare(conn, project, cache)
        try:
            fields, reply = _call_validated(backend, SCORE_SYSTEM, user, SCORE_SCHEMA, validate_scorecard, budget)
        except S.BudgetExhausted:
            _bump(summary, "not_scored", len(projects) - i)
            summary["stopped"] = "max-calls reached"
            break
        except S.Refused as exc:
            _bump(summary, "refused")
            _note_failure(conn, project["id"], "refused", exc, model)
            log.warning("%s:%s not scored: %s", rec.source, rec.source_id, exc)
            continue
        except S.ScorerUnavailable as exc:
            summary["error"] = str(exc)
            _bump(summary, "not_scored", len(projects) - i)
            break
        except CallFailed as exc:
            _note_error(summary, f"{rec.source}:{rec.source_id}: {exc}")
            _note_failure(conn, project["id"], "error" if exc.transport else "invalid", exc, model)
            log.warning("skipped %s:%s after a retry: %s", rec.source, rec.source_id, exc)
            fails = fails + 1 if exc.transport else 0
            if fails >= MAX_FAILS_IN_A_ROW:
                summary["error"] = f"stopped after {fails} failed calls in a row: {exc}"
                _bump(summary, "not_scored", len(projects) - i - 1)
                break
            continue
        fails = 0
        _save_scored(conn, _card(project["id"], fields, model=reply.model, stage=backend.stage,
                                 prompt_version=PROMPT_VERSION,
                                 evidence=_evidence(fields, signals, backend.name, flags,
                                                    notes.get(project["id"]), reply.meta)))
        _bump(summary, "scored")
        _emit(progress, summary, budget)


def _code_score(conn: sqlite3.Connection, projects: list[dict], summary: dict, cache: dict[str, Source],
                notes: dict[int, dict]) -> None:
    for project in projects:
        if db.latest_score(conn, project["id"]) is not None:
            continue  # never overwrite a real card with a code-only one
        rec = db.record_from_project(project)
        src = _source_for(project["source"], cache)
        signals = _signals(src, rec)
        fields = S.code_scorecard(rec, signals, _default_payoff(src, rec))
        flags = soft_physics_flags(rec)
        if flags:
            fields["physics_risk"] = "red flags in the text: " + ", ".join(flags)
        db.save_score(conn, _card(project["id"], fields, model="code", stage="code",
                                  prompt_version=CODE_VERSION,
                                  evidence=_evidence(fields, signals, "none", flags, notes.get(project["id"]))))
        _bump(summary, "scored")


def _batch_score(conn: sqlite3.Connection, backend: S.ApiBackend, projects: list[dict], budget: Budget,
                 summary: dict, cache: dict[str, Source], notes: dict[int, dict]) -> int:
    """Message Batches path (50% cheaper, asynchronous). Returns how many were not submitted."""
    if not budget.take(len(projects)):
        return len(projects)
    items: list[tuple[str, str, str, dict]] = []
    meta: dict[str, dict] = {}
    for p in projects:
        rec, src, signals, flags, user = _prepare(conn, p, cache)
        cid = f"p{p['id']}"
        items.append((cid, SCORE_SYSTEM, user, SCORE_SCHEMA))
        meta[cid] = {"project_id": p["id"], "signals": signals, "flags": flags, "junk": notes.get(p["id"]),
                     "user": user}
    try:
        batch_id = backend.batch_submit(items)
    except (S.ScorerError, S.ScorerUnavailable) as exc:
        summary["error"] = f"batch submit failed: {exc}"
        return len(projects)
    pending = {"id": batch_id, "model": backend.model, "prompt_version": PROMPT_VERSION,
               "submitted_at": db.now(), "items": meta}
    _set_pending_batches(conn, [*_pending_batches(conn), pending])
    summary["batch_id"] = batch_id
    later = f"{batch_id} still processing; `archived score` collects it later (no new calls)"
    try:
        max_wait = float(config.env("ARCHIVED_BATCH_MAX_WAIT", "3600") or 3600)
    except ValueError:
        max_wait = 3600.0
    try:
        if S.wait_for_batch(backend, batch_id, max_wait):
            _collect_batch(conn, backend, pending, budget, summary)
        else:
            summary["batch_pending"] = later
    except (S.ScorerError, S.ScorerUnavailable) as exc:  # saved as pending: nothing is lost
        log.warning("batch %s: %s", batch_id, exc)
        summary["batch_pending"] = later
    return 0


def _collect_batch(conn: sqlite3.Connection, backend: S.ApiBackend, pending: dict, budget: Budget,
                   summary: dict) -> None:
    """Save the cards of an ended batch. A batch submitted under an OLDER prompt version (still
    pending when archived was upgraded) is checked against what that prompt asked for: its
    already-paid results are saved with their own prompt_version (market unknown, summary "").
    Its items are never retried here (a retry would pay again, with a user message built by
    the old code); a record whose old result is unusable stays in the normal queue."""
    results = backend.batch_results(pending["id"])
    version = pending.get("prompt_version") or PROMPT_VERSION
    stale = version != PROMPT_VERSION
    for cid, item in (pending.get("items") or {}).items():
        pid = item.get("project_id")
        if not isinstance(pid, int) or db.get_project(conn, pid) is None:
            continue
        res = results.get(cid, S.ScorerError("missing from batch results"))
        fields = reply = None
        if isinstance(res, S.ModelReply):
            try:
                fields, reply = validate_scorecard(res.data, legacy=stale), res
            except InvalidOutput as exc:
                res = exc
        if fields is None and stale:
            _note_error(summary, f"batch item {cid} (prompt {version}): {res}; it is scored again with the "
                                 "current prompt")
            continue
        if fields is None and not isinstance(res, S.Refused):
            # one synchronous retry for invalid or failed batch items
            try:
                fields, reply = _call_validated(backend, SCORE_SYSTEM, item.get("user") or "", SCORE_SCHEMA,
                                                validate_scorecard, budget, attempts=1)
            except (S.BudgetExhausted, CallFailed, S.Refused, S.ScorerUnavailable) as exc:
                res = exc
        if fields is None:
            if isinstance(res, S.Refused):
                _bump(summary, "refused")
                _note_failure(conn, pid, "refused", res, backend.model)
            else:
                _note_error(summary, f"batch item {cid}: {res}")
                if isinstance(res, (InvalidOutput, CallFailed)):
                    kind = "error" if isinstance(res, CallFailed) and res.transport else "invalid"
                    _note_failure(conn, pid, kind, res, backend.model)
            continue
        _save_scored(conn, _card(pid, fields, model=reply.model, stage="llm", prompt_version=version,
                                 evidence=_evidence(fields, item.get("signals") or {}, "api-batch",
                                                    item.get("flags") or [], item.get("junk"))))
        _bump(summary, "scored")
    _set_pending_batches(conn, [b for b in _pending_batches(conn) if b.get("id") != pending["id"]])


def _collect_pending(conn: sqlite3.Connection, backend: Any, budget: Budget, summary: dict) -> None:
    if not isinstance(backend, S.ApiBackend):
        return
    for pending in _pending_batches(conn):
        try:
            if backend.batch_ended(pending["id"]):
                _collect_batch(conn, backend, pending, budget, summary)
                _bump(summary, "batches_collected")
        except (S.ScorerError, S.ScorerUnavailable) as exc:
            log.warning("could not check batch %s: %s", pending.get("id"), exc)


# ============================================================================ entry points


def _sources_for_run(source: str | None) -> list[Source]:
    if source:
        return [get_source(source)]
    found = [s for s in all_sources() if s.name not in BY_NAME_ONLY]
    if not found:
        raise SourceUnavailable("no sources are installed yet (archived/sources/*.py)")
    return found


def _split(limit: int, n: int) -> list[int]:
    base, extra = divmod(max(0, int(limit)), max(1, n))
    return [base + (1 if i < extra else 0) for i in range(n)]


def run_find_more(conn: sqlite3.Connection, source: str | None = None, limit: int = 100,
                  max_calls: int = config.DEFAULT_MAX_CALLS, *, progress: Progress = None) -> dict:
    """Fetch up to `limit` NEW records (split across sources when source is None), then stages 0-2."""
    budget = Budget(conn, f"find-more --source {source or 'all'} --limit {limit}", max_calls)
    summary = _summary("find-more", budget, _scorer_label(), source=source or "all", fetched=0, new=0,
                       seen_before=0, dropped=0, scored=0)
    try:
        sources = _sources_for_run(source)
        unavailable: dict[str, str] = {}
        kept: list[int] = []
        notes: dict[int, dict] = {}
        for src, n in zip(sources, _split(limit, len(sources))):
            if n <= 0:
                continue
            state = db.get_source_state(conn, src.name)
            try:
                records, new_state = src.fetch(n, dict(state))
            except SourceUnavailable as exc:
                if source:
                    raise
                unavailable[src.name] = str(exc)
                continue
            except Exception as exc:  # one broken source must not sink an all-sources run
                if source:
                    raise
                log.warning("%s fetch failed", src.name, exc_info=True)
                unavailable[src.name] = f"fetch failed: {exc.__class__.__name__}: {clean_line(exc, 200)}"
                continue
            records = list(records or [])
            if len(records) > n:
                log.warning("%s returned %d records for limit %d", src.name, len(records), n)
            ids, junk_notes = _ingest(conn, src, records, budget, summary, progress)
            db.set_source_state(conn, src.name, new_state if isinstance(new_state, dict) else state)
            kept.extend(ids)
            notes.update(junk_notes)
        if unavailable:
            summary["unavailable"] = unavailable
            if len(unavailable) == len(sources):
                raise SourceUnavailable("; ".join(f"{k}: {v}" for k, v in unavailable.items()))
        summary["new_kept"] = len(kept)
        _score_backlog(conn, source, budget, summary, progress, notes, first_ids=kept)
    except S.ScorerUnavailable as exc:
        summary["error"] = str(exc)
    except BaseException:
        _finish(summary, budget)
        raise
    return _finish(summary, budget)


def _score_backlog(conn: sqlite3.Connection, source: str | None, budget: Budget, summary: dict,
                   progress: Progress, notes: dict[int, dict], first_ids: Any = ()) -> None:
    """Stage 2 for find-more / import: every record with no card yet, up to the run's calls.
    What this run just kept (first_ids) is scored FIRST, then the backlog of earlier runs (one
    source: its queue order; all sources: interleaved round-robin)."""
    backend = S.get_scorer()
    if backend is None:
        projects = _unscored_for_code(conn, source)
    else:
        projects, info = _score_queue(conn, backend, budget.remaining, source, unscored_only=True,
                                      first_ids=first_ids)
        summary.update(info)
    summary["to_score"] = len(projects)
    _score_projects(conn, projects, budget, summary, progress, notes, backend=backend)
    summary["unscored_left"] = db.count_unscored(conn)  # `archived score` (or SCORE on the board) takes the rest
    if summary.get("more_waiting") and budget.remaining == 0:
        summary.setdefault("stopped", "max-calls reached")


def run_import(conn: sqlite3.Connection, source: str, path: str | Path,
               max_calls: int = config.DEFAULT_MAX_CALLS, *, progress: Progress = None) -> dict:
    """Load a local bulk file for one source, then stages 0-2."""
    path = Path(path)
    budget = Budget(conn, f"import --source {source} {path.name}", max_calls)
    summary = _summary("import", budget, _scorer_label(), source=source, file=path.name, fetched=0, new=0,
                       seen_before=0, dropped=0, scored=0)
    try:
        src = get_source(source)
        records = list(src.import_file(path) or [])
        ids, notes = _ingest(conn, src, records, budget, summary, progress)
        summary["new_kept"] = len(ids)
        _score_backlog(conn, source, budget, summary, progress, notes, first_ids=ids)
    except S.ScorerUnavailable as exc:
        summary["error"] = str(exc)
    except BaseException:
        _finish(summary, budget)
        raise
    return _finish(summary, budget)


def run_score(conn: sqlite3.Connection, max_calls: int = config.DEFAULT_MAX_CALLS, *,
              source: str | None = None, progress: Progress = None) -> dict:
    """(Re)score records without a card at the current PROMPT_VERSION (up to max_calls)."""
    budget = Budget(conn, "score", max_calls)
    summary = _summary("score", budget, _scorer_label(), scored=0)
    try:
        backend = S.get_scorer()
        if backend is None:
            projects = _unscored_for_code(conn, source)
        else:
            _collect_pending(conn, backend, budget, summary)
            projects, info = _score_queue(conn, backend, budget.remaining, source, unscored_only=False)
            summary.update(info)  # more_waiting: run `archived score` again for the rest
        summary["to_score"] = len(projects)
        _score_projects(conn, projects, budget, summary, progress, backend=backend)
        summary["unscored_left"] = db.count_unscored(conn)
    except S.ScorerUnavailable as exc:
        summary["error"] = str(exc)
    except BaseException:
        _finish(summary, budget)
        raise
    return _finish(summary, budget)


def run_score_top(conn: sqlite3.Connection, top: int = 10, options: Any = None, filters: dict | None = None,
                  max_calls: int = config.DEFAULT_MAX_CALLS, *, progress: Progress = None) -> dict:
    """Re-score only the top N rows of a ranking whose `achievable` is still NULL (old cards).

    `archived score` leaves cards of an accepted older prompt version alone (re-scoring a whole
    board costs real money); this is the cheap way to give the rows that matter their achievable
    read. Same options and filters as `top`. Rows that already have achievable, refused or
    repeatedly invalid records and records waiting in a batch are skipped."""
    budget = Budget(conn, f"score --top {top}", max_calls)
    summary = _summary("score", budget, _scorer_label(), top=top, scored=0)
    try:
        backend = S.get_scorer()
        if backend is None:
            summary["error"] = ("score --top needs a model scorer: code-only cards carry no achievable "
                                "(set ARCHIVED_SCORER)")
            return _finish(summary, budget)
        f = ranking.normalize_filters(filters)
        rows = ranking.rank(db.board(conn, include_hidden=f["include_hidden"]), options, filters)[: max(0, int(top))]
        summary["candidates"] = len(rows)
        pending = _pending_project_ids(conn)
        failures = _failures(conn)
        model = str(getattr(backend, "model", "") or "")
        projects: list[dict] = []
        for row in rows:
            if row.get("achievable") is not None or row["id"] in pending:
                continue
            if _failure_verdict(failures.get(str(row["id"])), model) == "skip":
                continue
            project = db.get_project(conn, row["id"])
            if project is not None:
                projects.append(project)
        summary["to_score"] = len(projects)
        _score_projects(conn, projects, budget, summary, progress, backend=backend)
    except S.ScorerUnavailable as exc:
        summary["error"] = str(exc)
    except BaseException:
        _finish(summary, budget)
        raise
    return _finish(summary, budget)


# ============================================================================ stage 3


def _verified_card(latest: dict, v: dict, model: str, meta: dict) -> ScoreCard:
    names = {f.name for f in dc_fields(ScoreCard)}
    base = {k: latest[k] for k in names if k in latest}
    evidence = dict(latest.get("evidence") or {})
    before = {f: latest.get(f) for f in (*VERIFY_FIELDS, "difficulty")}
    reasons = dict(evidence.get("reasons") or {}) if isinstance(evidence.get("reasons"), dict) else {}
    for f, line in v["reasons"].items():
        reasons[f] = f"verified: {line}"
    evidence["reasons"] = reasons
    evidence["verify"] = {
        "version": VERIFY_VERSION, "model": model, "verified_on": db.now(),
        "prize_reality": v["prize_reality"], "prior_art": v["prior_art"], "summary": v["summary"],
        "sources": v["sources"], "unverified_sources_dropped": v["unverified_sources_dropped"],
        "before": before, **({"fallback": True} if meta.get("fallback") else {}),
    }
    base.update({f: v[f] for f in VERIFY_FIELDS})
    base.update(difficulty=v["difficulty"], stage="verified", model=model, evidence=evidence)
    base["prompt_version"] = latest.get("prompt_version") or PROMPT_VERSION
    base["obvious_combination"] = bool(base.get("obvious_combination"))
    return ScoreCard(**base)


def run_verify(conn: sqlite3.Connection, top: int = 10, options: Any = None, filters: dict | None = None,
               max_calls: int = config.DEFAULT_MAX_CALLS, *, progress: Progress = None) -> dict:
    """Web-check the current top N (for these rank options and filters); write stage="verified" cards."""
    budget = Budget(conn, f"verify --top {top}", max_calls)
    summary = _summary("verify", budget, _scorer_label(), top=top, verified=0, already_verified=0)
    try:
        verifier = S.get_verifier()
        if verifier is None:
            summary["error"] = ("verify needs web search: set ARCHIVED_SCORER=api or cli "
                                f"(now {summary['scorer']})")
            return _finish(summary, budget)
        f = ranking.normalize_filters(filters)
        rows = ranking.rank(db.board(conn, include_hidden=f["include_hidden"]), options, filters)[: max(0, int(top))]
        summary["candidates"] = len(rows)
        cache: dict[str, Source] = {}
        for i, row in enumerate(rows):
            latest = db.latest_score(conn, row["id"])
            project = db.get_project(conn, row["id"])
            if latest is None or project is None:
                continue
            if latest.get("stage") == "verified" and (latest.get("evidence") or {}).get("verify", {}).get("version") == VERIFY_VERSION:
                _bump(summary, "already_verified")
                continue
            rec = db.record_from_project(project)
            src = _source_for(rec.source, cache)
            user = verify_user_message(rec, latest, _signals(src, rec))
            result = None
            last: Exception | None = None
            for _attempt in range(2):  # invalid output or a failed call: retry once
                try:
                    data, urls, meta = verifier.verify(VERIFY_SYSTEM, user, VERIFY_TOOL, budget)
                    result = (validate_verify(data, urls), meta)
                    break
                except S.Refused as exc:
                    last = exc
                    break
                except (S.ScorerError, InvalidOutput) as exc:
                    last = exc
            if result is None:
                if isinstance(last, S.Refused):
                    _bump(summary, "refused")
                    log.warning("%s:%s not verified: %s", rec.source, rec.source_id, last)
                else:
                    _note_error(summary, f"{rec.source}:{rec.source_id}: {last}")
                continue
            v, meta = result
            db.save_score(conn, _verified_card(latest, v, meta.get("model") or verifier.model, meta))
            _bump(summary, "verified")
            _emit(progress, summary, budget)
    except S.BudgetExhausted:
        summary["stopped"] = "max-calls reached"
    except S.ScorerUnavailable as exc:
        summary["error"] = str(exc)
    except BaseException:
        _finish(summary, budget)
        raise
    return _finish(summary, budget)
