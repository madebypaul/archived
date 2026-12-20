"""archived command line. Every start prints the findings/ privacy reminder (to stderr).

    archived find-more [--source S] [--limit 100] [--max-calls 25]
    archived import --source S FILE [--max-calls 25]
    archived score [--source S] [--max-calls 25]
    archived score --top N [--rank-by ...] [filters] [--max-calls 25]
                 (re-score only the top N rows of that ranking that lack `achievable`)
    archived verify [--top 10] [--rank-by money,recognition] [filters] [--max-calls 25]
    archived top [--n 10] [--rank-by ...] [--source ...] [--years 1800-1950]
                 [--difficulty easy,medium] [--budget-min USD] [--budget-max USD]
                 [--category C] [--search TEXT] [--all] [--starred]
    archived brief ID
    archived export-starred
    archived backup [--to FOLDER]                (full private copy of the database)
    archived export [--to FOLDER] [--scores]     (public fields as JSON + CSV, for a website)
    archived serve [--port 8787]
    archived status ID STATUS [--note TEXT]      (extra: new/skipped/working/solved/dead;
                                                 "starred" = `star ID`, the status stays)
    archived star ID [--off]                     (the star: a flag beside the status)
    archived counts                              (extra: scanned / dropped / scored / ranked)
    archived retitle --source patents            (recompute derived patent titles + queue keys; code only)
    archived compact-db                          (shrink dropped rows, VACUUM; code only)
    archived patents build-cache [--project P] [--dataset D] [--table T] [--location US]
                                 [--max-gb GB] [--dry-run] [--yes]
                                 (one-time compact BigQuery table for patents FIND MORE)

The pipeline (archived.pipeline) and the server (archived.server) are imported
lazily, so `top`, `brief` and friends work even before those parts exist.
"""

from __future__ import annotations

import argparse
import importlib
import math
import sys
from pathlib import Path
from typing import Any

from archived import __version__, config

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_MISSING = 3


class MissingPart(RuntimeError):
    """A lazily imported part (pipeline, server, a dependency) is not available."""


# ----------------------------------------------------------------------------- lazy imports


def _lazy_module(module: str, what: str) -> Any:
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing == module or missing.startswith(module + ".") or module.startswith(missing + "."):
            raise MissingPart(
                f"{module} is not built yet, so `{what}` cannot run. "
                "Everything else (top, brief, export-starred, status, counts) still works."
            ) from exc
        raise MissingPart(
            f"{module} needs the package {missing!r}, which is not installed. "
            f"Install it (for example: pip install {missing.split('.')[0]}) and retry."
        ) from exc


def _pipeline(fn_name: str, what: str) -> Any:
    mod = _lazy_module("archived.pipeline", what)
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        raise MissingPart(
            f"archived.pipeline has no {fn_name}() yet, so `{what}` cannot run. "
            "Everything else (top, brief, export-starred, status, counts) still works."
        )
    return fn


def _source_unavailable_type() -> type[BaseException] | None:
    try:
        from archived.sources.base import SourceUnavailable

        return SourceUnavailable
    except Exception:  # pragma: no cover - base.py is part of the scaffold
        return None


# ----------------------------------------------------------------------------- output helpers


def _out(text: str = "") -> None:
    print(text)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _clip(text: Any, width: int) -> str:
    from archived.brief import clean  # strips control chars: scraped text can carry escape codes

    s = clean(text)
    if len(s) > width:
        s = s[: max(0, width - 1)] + "~"
    return s.ljust(width)


def _print_result(result: Any) -> None:
    if result is None:
        return
    if isinstance(result, dict):
        for k, v in result.items():
            _out(f"  {k}: {v}")
    elif isinstance(result, (list, tuple)):
        for item in result:
            _out(f"  {item}")
    else:
        _out(str(result))


def _print_counts(conn: Any) -> None:
    from archived import db

    c = db.counts(conn)
    waiting = db.count_unscored(conn)
    _out(f"{c['scanned']} scanned | {c['dropped']} dropped | {c['scored']} scored | "
         f"{c['ranked']} ranked | findings/ is private")
    if waiting:
        _out(f"{waiting} waiting for a score: `archived score` (each run scores up to --max-calls)")


def _run_status(result: Any) -> int:
    """Exit code for a pipeline summary: 1 when the run reports an error (spec: 1 = error)."""
    if isinstance(result, dict) and result.get("error"):
        _err(f"error: {result['error']}")
        return EXIT_ERROR
    return EXIT_OK


def _connect() -> Any:
    from archived import db

    return db.connect()


# ----------------------------------------------------------------------------- argument types


def _positive_int(text: str) -> int:
    try:
        v = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from exc
    if v <= 0:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {v}")
    return v


def _non_negative_int(text: str) -> int:
    try:
        v = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from exc
    if v < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {v}")
    return v


def _positive_float(text: str) -> float:
    try:
        v = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a number, got {text!r}") from exc
    if not math.isfinite(v) or not v > 0:
        raise argparse.ArgumentTypeError(f"must be a finite number more than 0, got {text}")
    return v


def _port(text: str) -> int:
    v = _positive_int(text)
    if v > 65535:
        raise argparse.ArgumentTypeError(f"port must be 1-65535, got {v}")
    return v


def _budget_bound(text: str) -> int | float:
    from archived.ranking import parse_budget_bound

    try:
        v = parse_budget_bound(text, "budget")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if v is None:
        raise argparse.ArgumentTypeError("expected a number of US dollars, e.g. 500 or 1,000")
    return v


OLD_BUDGET_HELP = ("--budget was replaced by --budget-min USD and --budget-max USD (inclusive; either one "
                   "hides unknown-cost rows), e.g. --budget-max 1000")


class _OldBudget(argparse.Action):
    """The v1 flag `--budget 1k|any`: refused with the new spelling (exit 2)."""

    def __call__(self, parser, namespace, values, option_string=None):  # noqa: ANN001
        parser.error(OLD_BUDGET_HELP)


def _one_source(text: str) -> str:
    from archived.ranking import normalize_source

    try:
        return normalize_source(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_max_calls(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max-calls", type=_non_negative_int, default=config.DEFAULT_MAX_CALLS,
                   help=f"cap on LLM calls for this run, all stages (default {config.DEFAULT_MAX_CALLS})")


def _add_rank_args(p: argparse.ArgumentParser, with_source: bool = True) -> None:
    p.add_argument("--rank-by", default="", metavar="OPTS",
                   help="comma list of: overall, money, patent, recognition, cheapest, impact")
    if with_source:
        p.add_argument("--source", action="append", default=None, metavar="S",
                       help="patents, ciphers, prizes, physics, medicine, skyplates (comma list or repeat)")
    p.add_argument("--years", default=None, metavar="FROM-TO", help="e.g. 1800-1950, 1900-, -1950")
    p.add_argument("--difficulty", default=None, metavar="LEVELS",
                   help="comma list of: easy, medium, hard, extreme")
    p.add_argument("--budget-min", type=_budget_bound, default=None, metavar="USD",
                   help="cost at least this many dollars (inclusive); hides unknown-cost rows")
    p.add_argument("--budget-max", type=_budget_bound, default=None, metavar="USD",
                   help="cost at most this many dollars (inclusive); hides unknown-cost rows")
    p.add_argument("--budget", action=_OldBudget, nargs="?", help=argparse.SUPPRESS)
    p.add_argument("--category", default=None, help="only with exactly one --source")
    p.add_argument("--search", default=None, metavar="TEXT", help="match title, why, summary, excerpt or source id")
    p.add_argument("--all", dest="include_hidden", action="store_true",
                   help="include skipped and dead projects")
    p.add_argument("--starred", dest="starred_only", action="store_true",
                   help="only starred projects (skipped/dead ones need --all too)")


def _rank_inputs(args: argparse.Namespace) -> tuple[list[str], dict]:
    from archived import ranking
    from archived.models import BY_NAME_ONLY, SOURCES

    options = ranking.normalize_options(args.rank_by)
    sources = args.source
    if not (sources or args.starred_only or args.search):  # same default as the page
        sources = [s for s in SOURCES if s not in BY_NAME_ONLY]
    filters = ranking.make_filters(
        sources=sources, years=args.years, difficulty=args.difficulty, budget_min=args.budget_min,
        budget_max=args.budget_max, category=args.category, search=args.search,
        include_hidden=args.include_hidden, starred_only=args.starred_only,
    )
    if filters["category"] and len(filters["sources"]) != 1:
        _err("note: --category only applies with exactly one --source; ignoring it")
        filters["category"] = None
    return options, filters


def _describe(options: list[str], filters: dict) -> str:
    parts = [f"rank by {', '.join(options) if options else 'best overall'}"]
    if filters["sources"]:
        parts.append("source " + ",".join(filters["sources"]))
    lo, hi = filters["years"]
    if lo is not None or hi is not None:
        from archived.ranking import format_year

        parts.append(f"years {format_year(lo, '')}-{format_year(hi, '')}")
    if filters["difficulty"]:
        parts.append("difficulty " + ",".join(filters["difficulty"]))
    lo, hi = filters["budget_min"], filters["budget_max"]
    if lo is not None and hi is not None:
        parts.append(f"budget ${lo:,}-${hi:,} (unknown cost hidden)")
    elif hi is not None:
        parts.append(f"budget <= ${hi:,} (unknown cost hidden)")
    elif lo is not None:
        parts.append(f"budget >= ${lo:,} (unknown cost hidden)")
    if filters["category"]:
        parts.append(f"category {filters['category']}")
    if filters["search"]:
        parts.append(f"search {filters['search']!r}")
    if filters["include_hidden"]:
        parts.append("including skipped/dead")
    if filters["starred_only"]:
        parts.append("starred only")
    return " | ".join(parts)


# ----------------------------------------------------------------------------- commands


class RunError(RuntimeError):
    """A pipeline run failed on its data or configuration (exit 1, not a usage error)."""


def _pipeline_run(fn: Any, *a: Any, **kw: Any) -> Any:
    """Call a pipeline entry point; a ValueError from inside it (a malformed import file, a bad
    ARCHIVED_SCORER...) is a run error (exit 1). Exit 2 stays for bad command-line usage."""
    try:
        return fn(*a, **kw)
    except ValueError as exc:
        raise RunError(str(exc)) from exc


def cmd_find_more(args: argparse.Namespace) -> int:
    run = _pipeline("run_find_more", "find-more")
    conn = _connect()
    try:
        result = _pipeline_run(run, conn, args.source, args.limit, args.max_calls)
        _print_result(result)
        _print_counts(conn)
    finally:
        conn.close()
    return _run_status(result)


def cmd_import(args: argparse.Namespace) -> int:
    path = Path(args.file).expanduser()
    if not path.is_file():
        _err(f"error: no such file: {path}")
        return EXIT_ERROR
    run = _pipeline("run_import", "import")
    conn = _connect()
    try:
        result = _pipeline_run(run, conn, args.source, path, args.max_calls)
        _print_result(result)
        _print_counts(conn)
    finally:
        conn.close()
    return _run_status(result)


def cmd_score(args: argparse.Namespace) -> int:
    if args.top:
        run = _pipeline("run_score_top", "score --top")
        options, filters = _rank_inputs(args)
        conn = _connect()
        try:
            _out(f"score top {args.top} without achievable: {_describe(options, filters)}")
            result = _pipeline_run(run, conn, args.top, options, filters, args.max_calls)
            _print_result(result)
            _print_counts(conn)
        finally:
            conn.close()
        return _run_status(result)
    run = _pipeline("run_score", "score")
    conn = _connect()
    try:
        if args.source:
            result = _pipeline_run(run, conn, args.max_calls, source=args.source)
        else:
            result = _pipeline_run(run, conn, args.max_calls)
        _print_result(result)
        _print_counts(conn)
    finally:
        conn.close()
    return _run_status(result)


def cmd_verify(args: argparse.Namespace) -> int:
    options, filters = _rank_inputs(args)
    run = _pipeline("run_verify", "verify")
    conn = _connect()
    try:
        _out(f"verify top {args.top}: {_describe(options, filters)}")
        result = _pipeline_run(run, conn, args.top, options, filters, args.max_calls)
        _print_result(result)
        _print_counts(conn)
    finally:
        conn.close()
    return _run_status(result)


def cmd_top(args: argparse.Namespace) -> int:
    from archived import db, ranking
    from archived.models import NOT_NEXT_STATUSES

    options, filters = _rank_inputs(args)
    conn = _connect()
    try:
        rows = ranking.rank(db.board(conn, include_hidden=filters["include_hidden"]), options, filters)
        counts = db.counts(conn)
        approx = db.year_notes(conn)
    finally:
        conn.close()
    _out(_describe(options, filters))
    if not rows:
        if counts["ranked"] == 0:
            _out("nothing ranked yet: run `archived find-more` (or `archived import`) first.")
        elif filters["starred_only"]:
            _out("nothing starred matches: `archived star ID` stars a project.")
        else:
            _out(f"no project matches these filters ({counts['ranked']} ranked in total).")
        return EXIT_OK
    _out("")
    head = (f"{'#':>3}  {'SCORE':>5}  {'ID':>5}  {_clip('PROJECT', 40)}  {'YEAR':>8}  "
            f"{_clip('SOURCE', 9)}  {_clip('LEVEL', 7)}  {'COST':>8}  {_clip('PAYOFF', 7)}  WHY")
    _out(head)
    _out("-" * len(head.rstrip()) + "-" * 20)
    # NEXT goes to the first row that is still open: never a solved, skipped or dead project
    next_id = next((r["id"] for r in rows if r.get("status") not in NOT_NEXT_STATUSES), None)
    for r in rows[: args.n]:
        year = ranking.format_year(r.get("year"))
        if r["id"] in approx and r.get("year") is not None:
            year = "c." + year  # approximate (e.g. "18th century" stored as its first year)
        cost = f"${r['cost_usd']:,}" if r.get("cost_usd") is not None else "?"
        next_tag = "NEXT " if r["id"] == next_id else ""
        title = next_tag + (r.get("title") or "")
        _out(f"{r['rank']:>3}  {r['score']:>5}  {r['id']:>5}  {_clip(title, 40)}  {year:>8}  "
             f"{_clip(r.get('source_label'), 9)}  {_clip(r.get('difficulty'), 7)}  {cost:>8}  "
             f"{_clip(r.get('payoff'), 7)}  {_clip(r.get('why_line'), 60).rstrip()}")
    _out("")
    _out(ranking.SCORE_EXPLAIN)
    _out(f"{min(args.n, len(rows))} shown of {len(rows)} matching | {counts['ranked']} ranked | "
         f"`archived brief ID` writes the SOLVE brief")
    return EXIT_OK


def cmd_retitle(args: argparse.Namespace) -> int:
    from archived.sources import patents

    conn = _connect()
    try:
        counts = patents.retitle_stored(conn)
    finally:
        conn.close()
    _out(f"patents: {counts['examined']} kept rows examined | {counts['retitled']} titles changed | "
         f"{counts['queue_keys']} queue keys set or changed | {counts['unchanged']} unchanged (no model calls)")
    return EXIT_OK


def cmd_compact_db(args: argparse.Namespace) -> int:
    from archived import db

    conn = _connect()
    try:
        r = db.compact(conn)
    finally:
        conn.close()
    _out(f"{r['dropped']} dropped rows seen | {r['trimmed']} made lean | file "
         f"{r['bytes_before'] / 1e6:,.1f} MB -> {r['bytes_after'] / 1e6:,.1f} MB (no model calls)")
    return EXIT_OK


def cmd_brief(args: argparse.Namespace) -> int:
    from archived import brief

    conn = _connect()
    try:
        path = brief.write_brief(conn, args.id)
    except KeyError:
        _err(f"error: no project with id {args.id} (see `archived top` for ids)")
        return EXIT_ERROR
    finally:
        conn.close()
    _out(f"wrote {path}")
    _out("start the solving session from it (see 'Suggested session' inside).")
    return EXIT_OK


def cmd_export_starred(args: argparse.Namespace) -> int:
    from archived import brief

    conn = _connect()
    try:
        n = len(brief.starred_rows(conn))
        path = brief.export_starred(conn)
    finally:
        conn.close()
    _out(f"wrote {path} ({n} starred)")
    return EXIT_OK


def _size(path) -> str:
    return f"{path.stat().st_size / 1e6:,.1f} MB"


def cmd_backup(args: argparse.Namespace) -> int:
    from archived import backup

    path = backup.backup(args.to)
    _out(f"wrote {path} ({_size(path)}): everything, notes and scores included, so keep it private")
    return EXIT_OK


def cmd_export(args: argparse.Namespace) -> int:
    from archived import backup

    files, n = backup.export(args.to, scores=args.scores)
    _out(f"{n:,} records, " + ("with scores (private)" if args.scores else "public fields only"))
    for path in files:
        _out(f"wrote {path} ({_size(path)})")
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    from archived import db
    from archived.models import STAR_STATUS_ALIAS

    conn = _connect()
    try:
        db.set_status(conn, args.id, args.status, args.note)
        st = db.get_status(conn, args.id)
    except KeyError:
        _err(f"error: no project with id {args.id}")
        return EXIT_ERROR
    finally:
        conn.close()
    if args.status == STAR_STATUS_ALIAS:  # the old status: now the star flag, the status stays
        _out(f"{args.id}: starred (status {st['status']}; `archived star ID` is the new spelling)")
    else:
        _out(f"{args.id}: {args.status}" + (" (starred)" if st["starred"] else ""))
    return EXIT_OK


def cmd_star(args: argparse.Namespace) -> int:
    from archived import db

    conn = _connect()
    try:
        db.set_star(conn, args.id, not args.off)
        st = db.get_status(conn, args.id)
    except KeyError:
        _err(f"error: no project with id {args.id}")
        return EXIT_ERROR
    finally:
        conn.close()
    _out(f"{args.id}: {'starred' if st['starred'] else 'not starred'} (status {st['status']})")
    return EXIT_OK


def cmd_counts(args: argparse.Namespace) -> int:
    conn = _connect()
    try:
        _print_counts(conn)
    finally:
        conn.close()
    return EXIT_OK


def cmd_serve(args: argparse.Namespace) -> int:
    mod = _lazy_module("archived.server", "serve")
    app = getattr(mod, "app", None)
    if app is None:
        raise MissingPart("archived.server has no `app` yet, so `serve` cannot run.")
    try:
        import uvicorn
    except ModuleNotFoundError as exc:
        raise MissingPart("serve needs uvicorn: pip install uvicorn") from exc
    _out(f"archived board on http://127.0.0.1:{args.port}  (local only; Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=args.port)
    return EXIT_OK


def cmd_patents_build_cache(args: argparse.Namespace) -> int:
    from archived.sources import patents_cache

    opts = patents_cache.BuildOptions(
        project=args.project, dataset=args.dataset, table=args.table, location=args.location,
        max_gb=args.max_gb, dry_run=args.dry_run, yes=args.yes,
    )
    return patents_cache.build_cache(opts, runner_factory=patents_cache.default_cache_runner, out=_out, err=_err)


def _group_help(parser: argparse.ArgumentParser) -> Any:
    def show(args: argparse.Namespace) -> int:
        parser.print_help()
        return EXIT_USAGE

    return show


# ----------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    from archived.models import STAR_STATUS_ALIAS, STATUSES

    parser = argparse.ArgumentParser(
        prog="archived",
        description="A private index of old problems that modern tools can now solve. "
                    "It ranks candidates; it does not solve them.",
    )
    parser.add_argument("--version", action="version", version=f"archived {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("find-more", help="fetch new records, filter and score them (stages 0-2)")
    p.add_argument("--source", type=_one_source, default=None, help="one source (default: all)")
    p.add_argument("--limit", type=_positive_int, default=100, help="records to fetch (default 100)")
    _add_max_calls(p)
    p.set_defaults(func=cmd_find_more)

    p = sub.add_parser("import", help="load a local bulk file, filter and score it (stages 0-2)")
    p.add_argument("--source", type=_one_source, required=True)
    p.add_argument("file", metavar="FILE")
    _add_max_calls(p)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("score", help="(re)score records without a current scorecard")
    p.add_argument("--source", type=_one_source, default=None, help="only this source (default: all)")
    p.add_argument("--top", type=_positive_int, default=None, metavar="N",
                   help="instead: re-score only the top N rows of the ranking (same options and filters "
                        "as `top`) whose achievable is still empty (cards made before it existed)")
    _add_rank_args(p, with_source=False)
    _add_max_calls(p)
    p.set_defaults(func=cmd_score)

    p = sub.add_parser("verify", help="web-check the top N for the chosen ranking and filters")
    p.add_argument("--top", type=_positive_int, default=10)
    _add_rank_args(p)
    _add_max_calls(p)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("top", help="print the leaderboard")
    p.add_argument("--n", type=_positive_int, default=10)
    _add_rank_args(p)
    p.set_defaults(func=cmd_top)

    p = sub.add_parser("brief", help="write findings/briefs/<id>-<slug>.md")
    p.add_argument("id", type=_positive_int, metavar="ID")
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("retitle", help="recompute derived patent titles and queue keys in place (no model calls)")
    p.add_argument("--source", choices=("patents",), required=True, help="only patents have derived titles")
    p.set_defaults(func=cmd_retitle)

    p = sub.add_parser("compact-db", help="shrink dropped rows to a few fields and VACUUM (no model calls)")
    p.set_defaults(func=cmd_compact_db)

    p = sub.add_parser("export-starred", help="write findings/starred.md")
    p.set_defaults(func=cmd_export_starred)

    p = sub.add_parser("backup", help="copy the whole database to findings/backups (private)")
    p.add_argument("--to", metavar="FOLDER", help="another folder, such as a USB drive; never one that syncs")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("export", help="write findings/export/archive.json and .csv: what a website would use")
    p.add_argument("--to", metavar="FOLDER", help="another folder; never one that syncs")
    p.add_argument("--scores", action="store_true", help="include the private scorecards")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("serve", help="the leaderboard UI on 127.0.0.1")
    p.add_argument("--port", type=_port, default=config.DEFAULT_PORT)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("status", help="set my status for a project")
    p.add_argument("id", type=_positive_int, metavar="ID")
    p.add_argument("status", choices=(*STATUSES, STAR_STATUS_ALIAS), metavar="STATUS",
                   help=f"{', '.join(STATUSES)}; {STAR_STATUS_ALIAS} = `archived star ID` (the status stays)")
    p.add_argument("--note", default=None, help='private note ("" clears it)')
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("star", help="star a project (a flag beside its status); --off clears it")
    p.add_argument("id", type=_positive_int, metavar="ID")
    p.add_argument("--off", action="store_true", help="clear the star")
    p.set_defaults(func=cmd_star)

    p = sub.add_parser("counts", help="scanned / dropped / scored / ranked")
    p.set_defaults(func=cmd_counts)

    p = sub.add_parser("patents", help="patents source tools (build-cache)")
    p.set_defaults(func=_group_help(p))
    psub = p.add_subparsers(dest="patents_command", metavar="SUBCOMMAND")
    b = psub.add_parser(
        "build-cache",
        help="one-time compact BigQuery table for patents FIND MORE (dry-run first, asks before billing)",
        description="Build a small table in your own GCP project from patents-public-data.patents.publications "
                    "(same scope as the patents source: US, kind A, granted 1880-1995; the abstract and the "
                    "first 6000 characters of the description, as the fetch reads them). Always dry-runs first "
                    "and prints the estimate at $6.25 per TiB (first 1 TiB per month free). Then set "
                    "ARCHIVED_BQ_CACHE_TABLE in .env.",
    )
    b.add_argument("--project", default=None, help="GCP project that owns and pays for the table "
                                                   "(default: GOOGLE_CLOUD_PROJECT)")
    b.add_argument("--dataset", default="archived_cache", help="dataset, created if needed (default archived_cache)")
    b.add_argument("--table", default="patents_compact", help="table name (default patents_compact)")
    b.add_argument("--location", default="US", help="dataset location (default US, where the public data is)")
    b.add_argument("--max-gb", type=_positive_float, default=None, metavar="GB",
                   help="refuse if the dry run says more than this many GB (10^9 bytes); "
                        "default ARCHIVED_BQ_MAX_GB (900)")
    b.add_argument("--dry-run", action="store_true", help="print the estimate and the SQL, create nothing")
    b.add_argument("--yes", action="store_true", help="skip the y/N confirmation (needed without a terminal)")
    b.set_defaults(func=cmd_patents_build_cache)
    return parser


def main(argv: list[str] | None = None) -> int:
    config.load_env()
    _err(config.REMINDER)
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help / --version / usage errors
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_USAGE
    unavailable = _source_unavailable_type()
    try:
        return int(args.func(args) or EXIT_OK)
    except MissingPart as exc:
        _err(f"error: {exc}")
        return EXIT_MISSING
    except RunError as exc:
        _err(f"error: {exc}")
        return EXIT_ERROR
    except ValueError as exc:
        _err(f"error: {exc}")
        return EXIT_USAGE
    except KeyboardInterrupt:
        _err("interrupted")
        return 130
    except Exception as exc:
        if unavailable is not None and isinstance(exc, unavailable):
            _err(f"source unavailable: {exc}")
            return EXIT_ERROR
        raise


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
