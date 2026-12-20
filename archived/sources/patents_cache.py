"""`archived patents build-cache`: a one-time compact BigQuery table for the patents source.

Why: the patents fetch reads `description_localized` of
`patents-public-data.patents.publications`, and BigQuery bills whole columns, so
every FIND MORE scans hundreds of GB. This command pays once to copy just the
patents source's scope into a small table in your own project:

- the same scope as the source (`patents.scope_where`): US, kind code A,
  granted 1880-01-01..1995-12-31;
- columns: publication_number, grant_date, filing_date, priority_date, title
  (English), cpc_codes (ARRAY<STRING>), cpc_first, text (the first 2000
  characters of the English description, else of the English abstract),
  text_source ('description' | 'abstract' | NULL) and has_abstract;
- clustered by grant_date.

Then set `ARCHIVED_BQ_CACHE_TABLE=project.dataset.table` and the fetch queries
only that table (see `PatentsSource.fetch`).

Cost guard: the SELECT is always dry-run first and the estimate printed at
$6.25 per TiB (on-demand; the first 1 TiB per month is free). Nothing runs when
the estimate is over --max-gb, or without a y/N confirmation (--yes skips it;
with no terminal and no --yes it refuses). The one real job carries
maximum_bytes_billed = dry-run bytes + 10%, never above --max-gb, so BigQuery
itself refuses to overspend.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from archived.sources import patents as P
from archived.sources.base import SourceUnavailable

DEFAULT_DATASET = "archived_cache"
DEFAULT_TABLE = "patents_compact"
DEFAULT_LOCATION = "US"  # the public patents dataset lives in the US multi-region
TEXT_CHARS = 2000
USD_PER_TIB = 6.25  # BigQuery on-demand query price
FREE_TIB_PER_MONTH = 1.0
TIB = 2**40
MARGIN_PERCENT = 10  # maximum_bytes_billed = dry-run bytes + 10%, never above --max-gb


# --------------------------------------------------------------------------- SQL


def select_sql() -> str:
    """The SELECT the cache is built from. Scope and column expressions come from the source."""
    return f"""
WITH src AS (
  SELECT
    publication_number,
    grant_date,
    filing_date,
    priority_date,
    {P.TITLE_EN_SQL} AS title,
    {P.CPC_CODES_SQL} AS cpc_codes,
    {P.CPC_FIRST_SQL} AS cpc_first,
    (SELECT LEFT(TRIM(d.text), {TEXT_CHARS}) FROM UNNEST(description_localized) AS d WHERE d.language = 'en' LIMIT 1) AS description,
    (SELECT LEFT(TRIM(a.text), {TEXT_CHARS}) FROM UNNEST(abstract_localized) AS a WHERE a.language = 'en' LIMIT 1) AS abstract
  FROM `{P.BQ_TABLE}`
  WHERE {P.scope_where(str(P.DATE_FROM), str(P.DATE_TO))}
)
SELECT
  publication_number,
  grant_date,
  filing_date,
  priority_date,
  title,
  cpc_codes,
  cpc_first,
  COALESCE(NULLIF(description, ''), NULLIF(abstract, '')) AS text,
  CASE
    WHEN NULLIF(description, '') IS NOT NULL THEN 'description'
    WHEN NULLIF(abstract, '') IS NOT NULL THEN 'abstract'
  END AS text_source,
  NULLIF(abstract, '') IS NOT NULL AS has_abstract
FROM src
""".strip()


def build_sql(table_id: str) -> str:
    """The one CREATE OR REPLACE TABLE ... AS SELECT that builds the cache."""
    P.parse_table_id(table_id)  # never put an unchecked id into SQL
    note = (f"archived patents cache: {P.BQ_TABLE}, {P.SCOPE_COUNTRY} kind {P.SCOPE_KIND} granted "
            f"{P.YEAR_MIN}-{P.YEAR_MAX}, text = first {TEXT_CHARS} chars of the English description, "
            "else the abstract. Built by archived patents build-cache.")
    return f"""
CREATE OR REPLACE TABLE `{table_id}`
CLUSTER BY grant_date
OPTIONS (description = "{note}")
AS
{select_sql()}
""".strip()


# --------------------------------------------------------------------------- money


def estimate_usd(n_bytes: int) -> float:
    """List price of scanning n_bytes on-demand, ignoring the free tier."""
    return n_bytes / TIB * USD_PER_TIB


def estimate_usd_after_free_tier(n_bytes: int) -> float:
    """Price if none of this month's free 1 TiB has been used yet."""
    return max(0.0, n_bytes / TIB - FREE_TIB_PER_MONTH) * USD_PER_TIB


def with_margin(dry_bytes: int) -> int:
    """dry_bytes + MARGIN_PERCENT, rounded up (integer math, no float drift)."""
    return int(dry_bytes) + -(-int(dry_bytes) * MARGIN_PERCENT // 100)


def job_cap(dry_bytes: int, max_bytes: int) -> int:
    """maximum_bytes_billed for the build: dry run + MARGIN_PERCENT, never above max_bytes."""
    return min(with_margin(dry_bytes), int(max_bytes))


def _gb(n: int) -> str:
    return f"{n / P.GB:,.1f} GB"


def _usd(x: float) -> str:
    return f"${x:,.2f}"


# --------------------------------------------------------------------------- BigQuery runner


class CacheRunner(Protocol):
    def dry_run(self, sql: str) -> int:
        """Bytes the statement would process."""

    def table_info(self, table_id: str) -> dict[str, int] | None:
        """{"rows", "bytes"} of an existing table, or None if it does not exist."""

    def ensure_dataset(self, project: str, dataset: str, location: str) -> bool:
        """Create the dataset if needed (True if created)."""

    def run(self, sql: str, max_bytes: int) -> int:
        """Run the statement with maximum_bytes_billed=max_bytes; return bytes billed."""


class GoogleCacheRunner:
    """CacheRunner on google-cloud-bigquery. Errors become SourceUnavailable."""

    def __init__(self, client: Any, bigquery: Any, errors: tuple[type[BaseException], ...],
                 location: str, not_found: tuple[type[BaseException], ...] = ()):
        self._client = client
        self._bq = bigquery
        self._errors = errors
        self._location = location
        self._not_found = not_found

    def _fail(self, exc: BaseException) -> SourceUnavailable:
        msg = P.explain_bq_error(exc)
        low = str(exc).lower()
        if "bytesbilledlimitexceeded" in low.replace(" ", "") or "bytes billed" in low:
            msg = (f"patents build-cache: BigQuery stopped the job at its byte cap ({str(exc)[:300]}). "
                   "Nothing was billed beyond the cap. Re-run to see a fresh dry-run estimate; raise --max-gb "
                   "only if you accept the new cost.")
        return SourceUnavailable(msg)

    def dry_run(self, sql: str) -> int:
        cfg = self._bq.QueryJobConfig(dry_run=True, use_query_cache=False)
        try:
            job = self._client.query(sql, job_config=cfg, location=self._location)
            return int(job.total_bytes_processed or 0)
        except self._errors as exc:
            raise self._fail(exc) from exc

    def table_info(self, table_id: str) -> dict[str, int] | None:
        try:
            t = self._client.get_table(table_id)
        except self._not_found:
            return None
        except self._errors as exc:
            raise self._fail(exc) from exc
        return {"rows": int(t.num_rows or 0), "bytes": int(t.num_bytes or 0)}

    def ensure_dataset(self, project: str, dataset: str, location: str) -> bool:
        ds_id = f"{project}.{dataset}"
        try:
            existing = self._client.get_dataset(ds_id)
        except self._not_found:
            existing = None
        except self._errors as exc:
            raise self._fail(exc) from exc
        if existing is not None:
            where = str(getattr(existing, "location", "") or "")
            if where and where.upper() != location.upper():
                raise SourceUnavailable(
                    f"patents build-cache: dataset {ds_id} is in {where}, not {location}. "
                    f"Pick another --dataset, or pass --location {where} (the public patents data is in US)."
                )
            return False
        ds = self._bq.Dataset(ds_id)
        ds.location = location
        try:
            self._client.create_dataset(ds, exists_ok=True)
        except self._errors as exc:
            raise self._fail(exc) from exc
        return True

    def run(self, sql: str, max_bytes: int) -> int:
        if int(max_bytes) <= 0:
            raise SourceUnavailable("patents build-cache: refusing to run a job without a positive byte cap.")
        cfg = self._bq.QueryJobConfig(maximum_bytes_billed=int(max_bytes), use_query_cache=False)
        try:
            job = self._client.query(sql, job_config=cfg, location=self._location)
            job.result()
            return int(job.total_bytes_billed or 0)
        except self._errors as exc:
            raise self._fail(exc) from exc


def default_cache_runner(project: str, location: str) -> CacheRunner:
    client, bigquery, err_t = P.bigquery_client(project)
    not_found: tuple[type[BaseException], ...] = ()
    try:
        from google.api_core import exceptions as api_exc

        not_found = (api_exc.NotFound,)
    except ImportError:  # pragma: no cover - comes with google-cloud-bigquery
        pass
    return GoogleCacheRunner(client, bigquery, err_t, location, not_found)


# --------------------------------------------------------------------------- the command


@dataclass
class BuildOptions:
    project: str | None = None  # default: GOOGLE_CLOUD_PROJECT
    dataset: str = DEFAULT_DATASET
    table: str = DEFAULT_TABLE
    location: str = DEFAULT_LOCATION
    max_gb: float | None = None  # default: ARCHIVED_BQ_MAX_GB (900)
    dry_run: bool = False
    yes: bool = False


def _is_tty() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def build_cache(
    opts: BuildOptions,
    runner_factory: Callable[[str, str], CacheRunner] | None = None,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] | None = None,
    ask: Callable[[str], str] | None = None,
    is_tty: Callable[[], bool] | None = None,
) -> int:
    """Dry-run, check the cap, confirm, then build. Returns an exit code (0 ok, 1 refused/failed).

    Raises ValueError for bad usage (no project, a malformed id) and SourceUnavailable for
    BigQuery or setup problems.
    """
    err = err or (lambda text: print(text, file=sys.stderr))
    ask = ask or input
    is_tty = is_tty or _is_tty
    project = (opts.project or os.environ.get("GOOGLE_CLOUD_PROJECT", "")).strip()
    if not project:
        raise ValueError("no project: pass --project <gcp-project-id> or set GOOGLE_CLOUD_PROJECT in .env")
    table_id = f"{project}.{opts.dataset}.{opts.table}"
    P.parse_table_id(table_id)
    location = (opts.location or DEFAULT_LOCATION).strip()
    if opts.max_gb is None:
        max_bytes = P.max_bytes_from_env()
        cap_name = "--max-gb (from ARCHIVED_BQ_MAX_GB)"
    else:
        if not opts.max_gb > 0:
            raise ValueError("--max-gb must be more than 0")
        max_bytes = int(opts.max_gb * P.GB)
        cap_name = "--max-gb"

    runner = (runner_factory or default_cache_runner)(project, location)
    if location.upper() != DEFAULT_LOCATION:
        err(f"note: {P.BQ_TABLE} is in the {DEFAULT_LOCATION} multi-region; a dataset in {location} cannot read it.")

    out(f"target table: {table_id} (location {location})")
    out(f"source: {P.BQ_TABLE}, {P.SCOPE_COUNTRY} kind {P.SCOPE_KIND}, granted {P.YEAR_MIN}-{P.YEAR_MAX}")
    out("dry run (free) ...")
    dry = runner.dry_run(select_sql())
    out(f"dry run: {dry:,} bytes = {_gb(dry)} = {dry / TIB:.3f} TiB")
    out(f"estimated cost: {_usd(estimate_usd(dry))} at {_usd(USD_PER_TIB)} per TiB (on-demand). "
        f"The first {FREE_TIB_PER_MONTH:g} TiB per month is free: {_usd(estimate_usd_after_free_tier(dry))} "
        "if none of it is used yet this month.")
    over = dry > max_bytes
    suggest_gb = max(1, -(-with_margin(dry) // P.GB))
    existing = runner.table_info(table_id)
    if existing is not None:
        out(f"note: {table_id} already exists ({existing['rows']:,} rows, {_gb(existing['bytes'])}); "
            "building replaces it and is billed again.")

    if opts.dry_run:
        out("")
        out("SQL (one statement):")
        out(build_sql(table_id))
        out("")
        if over:
            out(f"note: the estimate is over {cap_name} = {max_bytes / P.GB:g} GB; a real build would refuse. "
                f"Pass --max-gb {suggest_gb} to accept it.")
        out("dry run only: nothing was created.")
        return 0

    if dry <= 0:
        err("refusing: the dry run reported 0 bytes, which is not plausible for this table. Nothing was created.")
        return 1
    if over:
        err(f"refusing: the estimate ({_gb(dry)}) is over {cap_name} = {max_bytes / P.GB:g} GB. "
            f"If you accept {_usd(estimate_usd(dry))}, re-run with --max-gb {suggest_gb}. Nothing was created.")
        return 1
    cap = job_cap(dry, max_bytes)
    out(f"byte cap for the job (maximum_bytes_billed): {cap:,} bytes = {_gb(cap)} "
        f"(dry run + {MARGIN_PERCENT}%, never above {cap_name})")

    if not opts.yes:
        if not is_tty():
            err("refusing: no terminal to confirm on. Re-run with --yes to build. Nothing was created.")
            return 1
        try:
            answer = ask(f"Build {table_id} now, about {_usd(estimate_usd(dry))} before the free tier? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            out("cancelled: nothing was created.")
            return 1

    if runner.ensure_dataset(project, opts.dataset, location):
        out(f"created dataset {project}.{opts.dataset} ({location})")
    out("building (one CREATE OR REPLACE TABLE ... AS SELECT; this takes a few minutes) ...")
    billed = runner.run(build_sql(table_id), cap)
    info = runner.table_info(table_id)
    out(f"done: billed {billed:,} bytes = {_gb(billed)} ({_usd(estimate_usd(billed))} before the free tier).")
    size = f" ({info['rows']:,} rows, {_gb(info['bytes'])})" if info else ""
    out(f"table: {table_id}{size}")
    out("")
    out("To use it, add this line to .env:")
    out(f"  ARCHIVED_BQ_CACHE_TABLE={table_id}")
    out("Every FIND MORE for patents (archived find-more --source patents, or the board's button) then "
        "queries only this table: dry-run first and capped by ARCHIVED_BQ_MAX_GB"
        + (f", about {_gb(info['bytes'])} per fetch at most." if info else "."))
    out("Remove the line to go back to the public table.")
    return 0
