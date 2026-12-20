"""archived board server (FastAPI). Local only: it binds 127.0.0.1 and answers only
to requests addressed to 127.0.0.1 / localhost (a DNS-rebinding guard).

    GET  /                        web/index.html (strict CSP, hashes of its inline blocks)
    GET  /api/board?include_hidden=0&starred_only=0&budget_min=&budget_max=   (budget bounds optional, USD, inclusive)
    GET  /api/weights             the ranking constants from archived.models (JS mirrors ranking.py)
    GET  /api/counts
    GET  /api/history?source=math,physics&from=&to=&undated=0&q=&hunt=0&offset=0&limit=200
                                  every kept record, oldest first, with counts per source and era
    GET  /api/project/{id}        one kept record, scored or not
    POST /api/status              {id, status, note?} -> {id, status, note, starred}
                                  (status "starred" is an alias: it stars the row, status unchanged)
    POST /api/star                {id, starred} -> {id, status, note, starred}
    POST /api/find-more           {source?, limit?, max_calls?} -> 202 {job}; one job at a time
    POST /api/score               {source?, max_calls?} -> 202 {job} (extra: score the backlog)
    GET  /api/jobs                recent jobs, newest first (extra: lets a reloaded page resume)
    GET  /api/jobs/{id}           job progress / result
    GET  /api/brief/{id}          writes findings/briefs/<id>-<slug>.md, returns the markdown
    POST /api/export-starred      writes findings/starred.md

The pipeline (archived.pipeline.run_find_more) is imported lazily, only when FIND MORE
is pressed, so the board works before (or without) it; a missing pipeline is a 503
with a clear message. find-more takes limit 1-1000 (default 100) and max_calls >= 0
(default 25, the same per-run cap as the CLI).

Local-only guards: Host must be 127.0.0.1/localhost; /api/ refuses requests a browser
marks cross-site or same-site (another local port); POSTs must be JSON and, when an
Origin is sent, same-origin. Every request opens its own SQLite connection (WAL), and the
find-more job opens its own in its worker thread.

Board rows carry extra keys: `cheapness`, computed by ranking.cheapness() so the
browser ranks with exactly the float Python uses (V8's Math.log10 and CPython's
math.log10 differ in the last bit for a few costs; ranking.py ignores that key), and,
for approximate dates ("18th century" stored as 1700), `year_approx` and `year_text`.
/api/counts adds `unscored` (records waiting for a first scorecard).

/api/board takes optional budget_min / budget_max (USD, inclusive, non-negative; min > max is
swapped): with either one set, rows outside the range and rows with unknown cost are left
out. Rows stay in id order (the browser ranks). A bad bound, or the old `budget` param, is a
422 with a clear message. starred_only=1 keeps only starred rows (skipped/dead ones still need
include_hidden=1). Every row carries `starred` (bool), a flag independent of `status`.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import inspect
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, StrictBool

from archived import brief, config, db, history, ranking
from archived.models import STAR_STATUS_ALIAS, STATUSES

log = logging.getLogger("archived.server")

WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_PATH = WEB_DIR / "index.html"
ICO_PATH = WEB_DIR / "archived.ico"
PIPELINE_MODULE = "archived.pipeline"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
MAX_FIND_LIMIT = 1000
MAX_NOTE_CHARS = 10_000
KEEP_JOBS = 20

_BLOCK = re.compile(r"<(script|style)(\s[^>]*)?>(.*?)</\1\s*>", re.DOTALL | re.IGNORECASE)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ----------------------------------------------------------------------------- pipeline


_ACTION = {"run_find_more": "FIND MORE", "run_score": "SCORE"}


class PipelineMissing(RuntimeError):
    """archived.pipeline (or one of its dependencies) is not available."""


def load_pipeline_fn(name: str = "run_find_more", module: str = PIPELINE_MODULE) -> Callable[..., Any]:
    """Import the pipeline lazily and return one of its entry points, or raise PipelineMissing."""
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if not missing or missing == module or missing.startswith(module + ".") or module.startswith(missing + "."):
            raise PipelineMissing(
                f"{module} is not built yet, so {_ACTION.get(name, name)} cannot run from the board. "
                "The board, statuses, briefs and the starred export still work."
            ) from exc
        raise PipelineMissing(
            f"{module} needs the package {missing!r}, which is not installed. "
            f"Install it (pip install {missing.split('.')[0]}) and restart `archived serve`."
        ) from exc
    except ImportError as exc:
        raise PipelineMissing(f"{module} failed to import ({exc}); {_ACTION.get(name, name)} is unavailable.") from exc
    fn = getattr(mod, name, None)
    if not callable(fn):
        raise PipelineMissing(f"{module} has no {name}() yet, so {_ACTION.get(name, name)} cannot run from the board.")
    return fn


def _accepts_progress(fn: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "progress" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


def _jsonable(value: Any) -> Any:
    """A JSON-safe copy (pipeline summaries may hold paths, sets, exceptions...)."""
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return str(value)


def _source_unavailable_type() -> type[BaseException] | None:
    try:
        from archived.sources.base import SourceUnavailable

        return SourceUnavailable
    except Exception:  # pragma: no cover - base.py is part of the scaffold
        return None


# ----------------------------------------------------------------------------- jobs


class Jobs:
    """In-memory background jobs (find-more). One active job at a time; recent ones kept."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}

    def active(self) -> dict | None:
        with self._lock:
            for job in self._jobs.values():
                if job["status"] in ("queued", "running"):
                    return json.loads(json.dumps(job))
        return None

    def create(self, kind: str, params: dict) -> dict | None:
        """Create a queued job, or return None when another job is still active."""
        with self._lock:
            if any(j["status"] in ("queued", "running") for j in self._jobs.values()):
                return None
            job_id = uuid.uuid4().hex[:12]
            job = {"id": job_id, "kind": kind, "status": "queued", "params": dict(params),
                   "progress": {}, "result": None, "error": None,
                   "created_at": _now(), "started_at": None, "finished_at": None}
            self._jobs[job_id] = job
            done = [k for k, j in self._jobs.items() if j["status"] not in ("queued", "running")]
            for k in done[: max(0, len(self._jobs) - KEEP_JOBS)]:
                self._jobs.pop(k, None)
                self._threads.pop(k, None)
            return json.loads(json.dumps(job))

    def update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(changes)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return json.loads(json.dumps(job)) if job is not None else None

    def list(self) -> list[dict]:
        with self._lock:
            return [json.loads(json.dumps(j)) for j in reversed(list(self._jobs.values()))]

    def start(self, job_id: str, target: Callable[[], None]) -> None:
        t = threading.Thread(target=target, name=f"archived-job-{job_id}", daemon=True)
        with self._lock:
            self._threads[job_id] = t
        t.start()

    def join(self, job_id: str, timeout: float | None = None) -> None:
        """Wait for a job's thread (tests)."""
        with self._lock:
            t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)


def _run_job(jobs: Jobs, job_id: str, fn: Callable[..., Any], params: dict, db_path: Path | None,
             kind: str = "find-more") -> None:
    jobs.update(job_id, status="running", started_at=_now())
    conn = None
    try:
        conn = db.connect(db_path)
        kwargs: dict[str, Any] = {}
        if _accepts_progress(fn):
            kwargs["progress"] = lambda summary: jobs.update(job_id, progress=_jsonable(summary))
        if kind == "score":  # run_score(conn, max_calls, *, source=None, progress=None)
            if params.get("source"):
                kwargs["source"] = params["source"]
            result = fn(conn, params["max_calls"], **kwargs)
        else:
            result = fn(conn, params["source"], params["limit"], params["max_calls"], **kwargs)
        result = _jsonable(result)
        progress = result if isinstance(result, dict) else {}
        jobs.update(job_id, status="done", result=result, finished_at=_now(),
                    **({"progress": progress} if progress else {}))
    except Exception as exc:  # the job reports every failure; the server keeps running
        unavailable = _source_unavailable_type()
        if unavailable is not None and isinstance(exc, unavailable):
            message = f"source unavailable: {exc}"
        elif isinstance(exc, ValueError):
            message = str(exc)
        else:
            log.exception("%s job %s failed", kind, job_id)
            message = f"{type(exc).__name__}: {exc}"
        jobs.update(job_id, status="error", error=message, finished_at=_now())
    finally:
        if conn is not None:
            conn.close()


# ----------------------------------------------------------------------------- request bodies


class StatusIn(BaseModel):
    id: int = Field(ge=1)
    status: str
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class StarIn(BaseModel):
    id: int = Field(ge=1)
    starred: StrictBool


class FindMoreIn(BaseModel):
    source: str | None = None
    limit: int = Field(default=100, ge=1, le=MAX_FIND_LIMIT)
    max_calls: int = Field(default=config.DEFAULT_MAX_CALLS, ge=0)


class ScoreIn(BaseModel):
    source: str | None = None
    max_calls: int = Field(default=config.DEFAULT_MAX_CALLS, ge=0)


# ----------------------------------------------------------------------------- page


def _csp_for(html: str) -> str:
    """CSP that allows exactly the page's own inline <script>/<style> blocks (by hash)."""
    scripts, styles = [], []
    for m in _BLOCK.finditer(html):
        digest = base64.b64encode(hashlib.sha256(m.group(3).encode("utf-8")).digest()).decode("ascii")
        (scripts if m.group(1).lower() == "script" else styles).append(f"'sha256-{digest}'")
    return "; ".join([
        "default-src 'none'",
        "script-src " + (" ".join(scripts) or "'none'"),
        "style-src " + (" ".join(styles) or "'none'"),
        "img-src 'self' data:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ])


def _host_name(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def _category_map(conn: Any) -> dict[str, list[str]]:
    """Declared source categories, plus any other category stored for that source."""
    declared = ranking.weights_payload()["categories"]
    out = {k: list(v) for k, v in declared.items()}
    rows = conn.execute(
        "SELECT DISTINCT source, category FROM projects"
        " WHERE drop_reason IS NULL AND category IS NOT NULL AND category <> ''"
        " ORDER BY source, category"
    ).fetchall()
    for r in rows:
        cats = out.setdefault(r["source"], [])
        if r["category"] not in cats:
            cats.append(r["category"])
    return out


# ----------------------------------------------------------------------------- app


def create_app(db_path: Path | str | None = None, *, allowed_hosts: set[str] | None = None,
               pipeline_module: str = PIPELINE_MODULE) -> FastAPI:
    """Build the app. db_path None = findings/archived.db (read at request time)."""
    hosts = {h.lower() for h in (allowed_hosts or LOCAL_HOSTS)}
    jobs = Jobs()
    app = FastAPI(title="archived", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.jobs = jobs
    app.state.db_path = Path(db_path) if db_path is not None else None

    def connect() -> Any:
        return db.connect(app.state.db_path)

    @app.middleware("http")
    async def local_only(request: Request, call_next: Callable[..., Any]) -> Response:
        host = request.headers.get("host", "")
        if _host_name(host) not in hosts:
            return JSONResponse({"detail": "archived only answers on 127.0.0.1 / localhost"}, status_code=403)
        # Browsers label every request; the API answers only its own page (or a typed URL / curl).
        if request.url.path.startswith("/api/") and request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return JSONResponse({"detail": "cross-site requests are refused"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin is not None and origin.lower() not in (f"http://{host}".lower(), f"https://{host}".lower()):
                return JSONResponse({"detail": "cross-origin requests are refused"}, status_code=403)
            ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                return JSONResponse({"detail": "send JSON (Content-Type: application/json)"}, status_code=415)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        try:
            html = INDEX_PATH.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise HTTPException(500, "archived/web/index.html is missing") from None
        return HTMLResponse(html, headers={"Content-Security-Policy": _csp_for(html)})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        try:
            data = ICO_PATH.read_bytes()
        except FileNotFoundError:
            raise HTTPException(404, "no icon") from None
        return Response(data, media_type="image/x-icon")

    @app.get("/api/board")
    def api_board(include_hidden: bool = Query(False), starred_only: bool = Query(False),
                  budget_min: str | None = Query(None), budget_max: str | None = Query(None),
                  budget: str | None = Query(None)) -> list[dict]:
        try:
            ranking.refuse_old_budget(budget)  # the old param: a clear 422, not silently ignored
            lo, hi = ranking.normalize_budget(budget_min, budget_max)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        conn = connect()
        try:
            rows = db.board(conn, include_hidden=include_hidden, starred_only=starred_only)
            approx = db.year_notes(conn)
        finally:
            conn.close()
        if lo is not None or hi is not None:
            rows = [r for r in rows if ranking.within_budget(r.get("cost_usd"), lo, hi)]
        for r in rows:
            r["cheapness"] = ranking.cheapness(r.get("cost_usd"))
            note = approx.get(r["id"])
            if note and r.get("year") is not None:
                r["year_approx"] = True
                r["year_text"] = note.get("year_text")
        return rows

    @app.get("/api/weights")
    def api_weights() -> dict:
        conn = connect()
        try:
            categories = _category_map(conn)
        finally:
            conn.close()
        return ranking.weights_payload(categories)

    @app.get("/api/counts")
    def api_counts() -> dict:
        conn = connect()
        try:
            return {**db.counts(conn), "unscored": db.count_unscored(conn)}
        finally:
            conn.close()

    @app.get("/api/history")
    def api_history(source: str | None = Query(None, max_length=200),
                    year_from: int | None = Query(None, alias="from", ge=-99999, le=99999),
                    year_to: int | None = Query(None, alias="to", ge=-99999, le=99999),
                    undated: bool = Query(False), q: str = Query("", max_length=200), hunt: bool = Query(False),
                    offset: int = Query(0, ge=0, le=10_000_000),
                    limit: int = Query(history.DEFAULT_LIMIT, ge=1, le=history.MAX_LIMIT)) -> dict:
        conn = connect()
        try:
            return history.timeline(conn, source=source or None, year_from=year_from, year_to=year_to,
                                    undated=undated, q=q, only_hunt=hunt, offset=offset, limit=limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        finally:
            conn.close()

    @app.get("/api/project/{project_id}")
    def api_project(project_id: int) -> dict:
        conn = connect()
        try:
            found = history.project(conn, project_id)
        finally:
            conn.close()
        if found is None:
            raise HTTPException(404, f"no project with id {project_id}")
        return found

    @app.post("/api/status")
    def api_status(body: StatusIn) -> dict:
        if body.status not in STATUSES and body.status != STAR_STATUS_ALIAS:
            raise HTTPException(422, f"status must be one of {', '.join(STATUSES)} "
                                     f"(or {STAR_STATUS_ALIAS}, which stars the project; see /api/star)")
        conn = connect()
        try:
            try:
                db.set_status(conn, body.id, body.status, body.note)
            except KeyError:
                raise HTTPException(404, f"no project with id {body.id}") from None
            return {"id": body.id, **db.get_status(conn, body.id)}
        finally:
            conn.close()

    @app.post("/api/star")
    def api_star(body: StarIn) -> dict:
        """Star or unstar a project; its status and note stay."""
        conn = connect()
        try:
            try:
                db.set_star(conn, body.id, body.starred)
            except KeyError:
                raise HTTPException(404, f"no project with id {body.id}") from None
            return {"id": body.id, **db.get_status(conn, body.id)}
        finally:
            conn.close()

    @app.post("/api/find-more", status_code=202)
    def api_find_more(body: FindMoreIn | None = None) -> Any:
        body = body or FindMoreIn()
        source = None
        if body.source not in (None, "", "all"):
            try:
                source = ranking.normalize_source(body.source)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        try:
            fn = load_pipeline_fn("run_find_more", pipeline_module)
        except PipelineMissing as exc:
            raise HTTPException(503, str(exc)) from None
        params = {"source": source, "limit": body.limit, "max_calls": body.max_calls}
        job = jobs.create("find-more", params)
        if job is None:
            return JSONResponse({"detail": "a find-more job is already running", "job": jobs.active()},
                                status_code=409)
        jobs.start(job["id"], lambda: _run_job(jobs, job["id"], fn, params, app.state.db_path))
        return jobs.get(job["id"])

    @app.post("/api/score", status_code=202)
    def api_score(body: ScoreIn | None = None) -> Any:
        """Score records still waiting for a card (the backlog find-more leaves past --max-calls)."""
        body = body or ScoreIn()
        source = None
        if body.source not in (None, "", "all"):
            try:
                source = ranking.normalize_source(body.source)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        try:
            fn = load_pipeline_fn("run_score", pipeline_module)
        except PipelineMissing as exc:
            raise HTTPException(503, str(exc)) from None
        params = {"source": source, "max_calls": body.max_calls}
        job = jobs.create("score", params)
        if job is None:
            return JSONResponse({"detail": "another job is already running", "job": jobs.active()},
                                status_code=409)
        jobs.start(job["id"], lambda: _run_job(jobs, job["id"], fn, params, app.state.db_path, kind="score"))
        return jobs.get(job["id"])

    @app.get("/api/jobs")
    def api_jobs() -> list[dict]:
        return jobs.list()

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: str) -> dict:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, f"no job {job_id!r} (jobs live only while the server runs)")
        return job

    @app.get("/api/brief/{project_id}")
    def api_brief(project_id: int, format: str = Query("text", pattern="^(text|json)$")) -> Response:
        conn = connect()
        try:
            try:
                path = brief.write_brief(conn, project_id)
            except KeyError:
                raise HTTPException(404, f"no project with id {project_id}") from None
        finally:
            conn.close()
        markdown = path.read_text(encoding="utf-8")
        if format == "json":
            return JSONResponse({"id": project_id, "filename": path.name, "path": _display_path(path),
                                 "markdown": markdown})
        return PlainTextResponse(markdown, media_type="text/plain; charset=utf-8",
                                 headers={"Content-Disposition": f'inline; filename="{path.name}"'})

    @app.post("/api/export-starred")
    def api_export_starred() -> dict:
        conn = connect()
        try:
            n = len(brief.starred_rows(conn))
            path = brief.export_starred(conn)
        finally:
            conn.close()
        return {"path": _display_path(path), "count": n}

    return app


app = create_app()


def serve(port: int = config.DEFAULT_PORT) -> None:
    """Run the board on 127.0.0.1 only."""
    import uvicorn

    print(f"archived board on http://127.0.0.1:{port}  (local only; Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":  # pragma: no cover
    config.load_env()
    print(config.REMINDER)
    serve()
