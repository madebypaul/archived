# archived: build spec (v1)

archived is an **index only**: a private, local leaderboard of old problems that
modern tools can now solve. It finds candidates, scores them, ranks them and
tracks what you did with them. **It does not solve anything.** Solving happens in
a separate working session, started from a SOLVE brief that archived exports.

## Non-negotiable rules

1. All private data lives in `findings/` (gitignored): database, caches, imports,
   briefs, exports. Print this reminder at every CLI start:
   `findings/ stays private until any provisional patent is filed. Old patents are public; your improvement is the secret.`
2. **Never invent identifiers.** `source_id`, `link`, year and title come only from
   real source records. The LLM output schema has no id/url fields. Seed files
   contain only entries verified against a page fetched while building, each with
   `verified_url` and `verified_on`.
3. Nothing is deleted. Dropped (junk) records stay in the DB with a `drop_reason`.
   Old scorecards stay; the newest one wins.
4. Never re-fetch or re-score the same thing: dedupe on `(source, source_id)`,
   skip records whose latest card has the current `prompt_version`.
5. `--max-calls` caps LLM calls per run across all stages. Default 25.
6. Scraped text is untrusted: escape it in the UI, never execute it, and tell the
   scorer it is data, not instructions.

## Layout and ownership

```
archived/
  models.py            shared contracts (do not change casually)
  sources/base.py      Source ABC
  sources/__init__.py  registry
  config.py            core: env/.env loading, findings dir, reminder text
  db.py                core: SQLite schema + API below
  ranking.py           core: weights/filters/tie-breaks in Python (CLI + tests)
  brief.py             core: SOLVE brief markdown export
  cli.py, __main__.py  core: CLI below
  history.py           core: the history view (every kept record, oldest first)
  backup.py            core: database backup, public JSON/CSV export
  pipeline/            scoring: stages, scorers (backends), provider (names the service), prompts, verify
  server.py            ui: FastAPI app
  web/index.html       ui: the single-file leaderboard
  hunt.py              core: which scored records are worth chasing (the board's default filter)
  needs.py             core: what the first test takes, laptop, hands-on or lab (the `laptop only` switch)
  sources/*.py         one file per source: math, physics, astronomy, medicine, ciphers, languages, prizes, patents
  sources/wikitopics.py  shared: Wikipedia category sources (not a Source itself)
  sources/oldreports.py  shared by physics and astronomy: old OSTI.gov reports that say they were stumped
  sources/skyplates.py  the plate part of astronomy: Harvard DASCH
  sources/patents_cache.py  one-time compact BigQuery table for patents (not a Source)
  sources/data/*.json  verified seed files
tests/                 pytest, no network by default
```

Python 3.11+, stdlib `sqlite3`, FastAPI + uvicorn, httpx, python-dotenv,
the model service's SDK (`pipeline/provider.py`). Optional extras: `google-cloud-bigquery`, `pyarrow`.

## Database (`findings/archived.db`)

Tables:
- `projects(id INTEGER PK, source, source_id, title, year, link, excerpt, category,
  extra_json, drop_reason NULL, fetched_at, UNIQUE(source, source_id))`
- `scores(id PK, project_id FK, <SCORE_FIELDS> INTEGER 0-100, cost_usd, difficulty,
  payoff, why_it_died, what_changed, why_line, first_test, physics_risk,
  summary TEXT NOT NULL DEFAULT '', obvious_combination INTEGER, evidence_json, model,
  prompt_version, stage, scored_at)`. `market` and `achievable` (both in SCORE_FIELDS) are the
  nullable sub-scores: NULL on cards scored before they existed. `achievable` = the chance one person
  with modern tools and a modest budget gets a verifiable win; it scales the rank (below).
  Dropped projects are stored lean (`db.lean_extra`, `db.compact`): no excerpt, a trimmed `extra_json`.
- `my_status(project_id PK FK, status, note, updated_at, starred INTEGER NOT NULL DEFAULT 0)`:
  `status` is one of `models.STATUSES` (new, skipped, working, solved, dead); `starred` is the
  star, a flag beside the status (a project can be working AND starred)
- `source_state(source PK, state_json, updated_at)`
- `runs(id PK, started_at, command, max_calls, calls_used, notes)`

`db.py` API (used by pipeline, server, cli):
```python
connect(path: Path | None = None) -> sqlite3.Connection   # creates findings/ + schema
upsert_project(conn, rec: RawRecord, drop_reason: str | None = None) -> tuple[int, bool]  # (id, is_new)
get_project(conn, project_id: int) -> dict | None
projects_to_score(conn, prompt_version: str | Collection[str], limit: int, source: str | None = None,
                  *, unscored_only=False, first_ids=()) -> list[dict]   # first_ids first, then the queue
save_score(conn, card: ScoreCard) -> int
latest_score(conn, project_id: int) -> dict | None
board(conn, include_hidden: bool = False, starred_only: bool = False) -> list[dict]  # see board row below
set_status(conn, project_id: int, status: str, note: str | None = None) -> None
                                                            # status "starred" = alias: stars it, status stays
set_star(conn, project_id: int, starred: bool) -> None     # KeyError for an unknown id
get_status(conn, project_id: int) -> dict                  # {status, note, starred}
get_source_state(conn, source: str) -> dict
set_source_state(conn, source: str, state: dict) -> None
start_run(conn, command: str, max_calls: int) -> int
add_calls(conn, run_id: int, n: int = 1) -> int            # returns calls used so far
counts(conn) -> dict                                        # scanned, dropped, scored, ranked
```

Migration: `connect()` brings a database made by older code up to date in place
(`PRAGMA table_info`, then `ALTER TABLE ADD COLUMN`; `db.MIGRATIONS` lists the columns,
`PRAGMA user_version` is `db.SCHEMA_VERSION`, now 4). It only adds columns, never drops or
rewrites a row: old cards get `market` and `achievable` NULL and `summary` "", old status rows `starred` 0.
One data step follows (`db.migrate_star`, idempotent, run on every connect): a row with the
old status `starred` becomes `starred = 1`, status `new` (note and updated_at kept).

`source_state` also holds one reserved row, `_pipeline` (pending Message Batches);
it is not a source and the server/UI ignore it.

`RawRecord.year`: BCE years are negative ints (`-1800` = 1800 BCE); `None` = the
source states no year. Displays write them as `1800 BCE`.

Board row (one per non-dropped project that has a scorecard):
```json
{"id": 1, "source": "patents", "source_label": "PATENT", "source_id": "US-1781541-A",
 "title": "...", "year": 1930, "link": "https://...", "excerpt": "...", "summary": "...",
 "category": "cooling", "solvable_now": 80, "proof": 70, "payout": 40, "market": 55,
 "ownable": 50, "recognition": 30, "impact": 60, "crowded": 20, "cost_usd": 140,
 "difficulty": "easy", "payoff": "build",
 "why_it_died": "MISSING_ENABLER", "what_changed": "...", "why_line": "...",
 "first_test": "...", "physics_risk": "...", "obvious_combination": false,
 "evidence": {}, "stage": "llm", "model": "<model id>",
 "status": "new", "note": null, "starred": false}
```

`market` is an int 0-100 or `null` (a card scored before market existed). `summary` is 2-3
plain-English sentences from the scorer, or `""` (old cards and code-only cards): displays
fall back to the excerpt. Scorer text, the summary included, has every URL removed (any
`scheme://`, `www.`, protocol-relative `//host.tld`, `javascript:` / `vbscript:` / `data:` /
`file:`). Briefs and the starred export also escape model text (`[ ] < > \` and backticks), so
it can never form a markdown link, image, raw HTML, autolink or code span.

## Ranking (`ranking.py`, mirrored in JS from `/api/weights`)

- Fields: `models.RANK_FIELDS`. `uncrowded = 100 - crowded`.
  `cheapness = clamp(200 - 50*log10(cost_usd), 0, 100)`: 100 at $100 or less
  (cost <= 0 -> 100), 50 at $1,000, 0 at $10,000+; unknown cost -> 50.
  `/api/weights` carries the constants (`cheapness.at_1usd`, `per_decade`, `unknown`)
  and the server adds each row's exact Python `cheapness` to `/api/board` rows, so the
  browser ranks with the same float.
- Selected options (any combination of `models.RANK_OPTIONS`, empty = overall):
  `weights = BASE_WEIGHTS + sum(RANK_BOOSTS[opt])`.
  `value = sum(w*v) / sum(w)` over RANK_FIELDS (`achievable` is not in the mean);
  `a = achievable`, or `solvable_now` when `achievable` is NULL / missing / not a finite number
  (clamped to 0-100); `score = round_half_up(value * f(a) * f(option value) for each picked option)`, `f(x) = 0.05 + 0.95 * x / 100`, where
  an option's value is the boost-weighted mean of its own fields (0 for `patent` on a row without `patent?`), and
  `round_half_up(x) = floor(x + 0.5)` (the same as JS `Math.round`; Python's banker's `round()` is
  NOT used). `rank()` also returns `achievable_used` (= a). `ranking.SCORE_EXPLAIN` is the one-line
  reason shown beside the score ("score = value × achievability: ...").
- Each option adds +3 to its fields (`recognition` also +1.5 to `proof`), so one picked option
  clearly reorders the board against the achievability factor.
  `money` boosts both `payout` and `market`: prizes AND build-and-sell.
- Unknown `market` (NULL): left out of that row's weighted mean, its weight removed from
  both sums. Never read as 0 or 50. (Raw rows: a value is read as Python `float()` reads text,
  in the JS mirror too; a market that is not a finite number is unknown, any other sub-score
  that is not a finite number counts as 0.)
- `patent` selected: its `ownable` boost counts only for rows whose `payoff` is (or lists)
  `patent?` (`models.CONDITIONAL_BOOSTS`; the weights differ per row). With `obvious_combination`
  true, `ownable` is also halved before scoring (`market` is never halved).
- Ties: higher score, higher `achievable_used`, higher `proof`, then lower `cost_usd` (unknown
  last), then title A-Z.
- Filters: `sources` (set), `years` (from, to inclusive; unknown year excluded only
  when a range is set), `difficulty` (set), `budget_min` / `budget_max` (USD, both
  inclusive), `category` (only when exactly one source is selected), text search over
  title/why_line/summary/excerpt/source_id (case-insensitive), `starred_only` (true keeps rows whose `starred` is exactly true; a
  non-boolean raises `ValueError`). Hidden statuses (`skipped`, `dead`) excluded unless asked,
  starred or not.
- Budget: each bound is a non-negative number or None (text such as `500`, `$1,000`,
  `2500.5` is accepted). Both None = no budget filter, unknown-cost rows KEPT. Either bound
  set = unknown-cost rows EXCLUDED, and so is every cost outside the range. `min > max` is
  swapped, like years. Negative or non-numeric values raise `ValueError`. The old `budget`
  key (`"<1k"`) raises a `ValueError` naming the new keys (`"any"` is accepted as a no-op).
- The filters dict (CLI -> `run_verify` -> `rank`, and `ranking.make_filters`) has the keys
  `sources`, `years` `(from, to)`, `difficulty`, `budget_min`, `budget_max`, `category`,
  `search`, `include_hidden`. Years as text: `1800-1950`, `1900-`, `-1950` (= up to 1950),
  `1900`, and BCE as `500BCE-1950` or `-500..1950`.
- `rank(rows, options, filters) -> list[dict]` adds `score` and `rank` keys.

## Pipeline (`pipeline/`)

Stages, each result saved so nothing re-runs:
0. **code**: `source.prefilter(rec)` + global physics gate (perpetual motion,
   over-unity, free-energy keywords) -> drop with reason. Free.
1. **ollama** (optional, only if `OLLAMA_URL` answers): "is this junk?" yes/no with
   reason for borderline records. Counts toward `--max-calls`.
2. **llm scorecard**: one call per record returns the whole ScoreCard (structured
   JSON, strict schema), including `market` (can ONE person build and sell a product,
   kit or service from it, and get there first?) and `summary` (2-3 plain-English
   sentences, at most about 420 characters, URLs removed). Payoff labels: `patent?`,
   `prize`, `name it`, `build`, `sell` (make it and sell it). Code signals from
   `source.code_signals` are given to the model as facts and stored in evidence.
   Default model: `provider.DEFAULT_MODEL` (small and cheap), low effort.
   A `None` code signal means unknown (never 0 or false); a non-USD prize has
   `prize_usd = None` plus `prize_amount` and `prize_currency` (no invented exchange rate).
3. **verify** (`archived verify --top 10 [filters]`): the model (effort medium) with web
   search checks the top N for the chosen filters: crowded, recognition, prize
   reality, prior art, difficulty. Writes a new card with `stage="verified"` and the
   evidence URLs it actually found. Never touches `projects.link`.

Scorer backends (`ARCHIVED_SCORER`):
- `api`: the service's official Python SDK (optional batches for big runs).
- `cli`: shells out to the service's command-line tool so scoring uses the user's own
  subscription. Validate the JSON strictly.
- `pipeline/provider.py` is the one code file that names the service; `OLD_NAMES` there keeps
  earlier `ARCHIVED_SCORER` values working.
- `ollama`: local model via `OLLAMA_URL` (`/api/chat` with `format` = JSON schema).
- `none`: code-only scorecard (stage `code`) from code signals with conservative
  defaults, so the board works with no AI at all. Its `market` is 40 for an expired patent
  (`patent_expired` signal), else 30 with reason "unknown"; its `summary` is always "".

`PROMPT_VERSION` constant; bump it when the rubric changes (now `score-v4-2026-12-20`:
achievable; v3 added market, sell, summary). Cards of `ACCEPTED_PROMPT_VERSIONS` (v4 and v3) count
as current, so `archived score` does not re-score the board; `archived score --top N [--rank-by ...
filters]` re-scores only the top N rows whose `achievable` is NULL (respecting `--max-calls`).
Stage 2 order: what a find-more/import run just kept first, then the backlog (one source: its queue
order, patents spread over category/5-year buckets by a code-only priority and `sha256(source_id)`;
all sources: round-robin across sources). A Message Batch
still pending from an older prompt version is collected with no new call: its paid results are
checked against what that prompt asked for (`market` may be missing -> NULL, `summary` "") and
saved with their own `prompt_version`; an unusable item is not retried there (the queue scores
it with the current prompt).

## CLI

```
archived find-more [--source S] [--limit 100] [--max-calls 25]   # fetch -> stages 0-2
archived import --source S FILE [--max-calls 25]                  # local bulk file -> stages 0-2
archived score [--source S] [--max-calls 25]                       # score records without a card
archived score --top N [--rank-by ...] [...filters] [--max-calls 25]  # re-score the top N rows lacking achievable
archived retitle --source patents                                  # derived patent titles + queue keys, code only
archived compact-db                                                # lean dropped rows + VACUUM, code only
archived verify [--top 10] [--rank-by money,recognition] [...filters]
archived top [--n 10] [--rank-by ...] [--source ...] [--years 1800-1950] [--difficulty easy,medium] [--budget-min USD] [--budget-max USD] [--starred]
archived brief ID                                                  # findings/briefs/<id>-<slug>.md
archived export-starred                                            # findings/starred.md
archived serve [--port 8787]                                       # 127.0.0.1 only
archived status ID STATUS [--note TEXT]                            # extra: new/skipped/working/solved/dead
archived backup [--to FOLDER]                                      # extra: dated copy of the private database
archived export [--to FOLDER] [--scores]                           # extra: public record as JSON + CSV
archived star ID [--off]                                           # extra: the star flag (status stays)
archived counts                                                    # extra: scanned/dropped/scored/ranked
archived patents build-cache [--project P] [--dataset archived_cache] [--table patents_compact]
                             [--location US] [--max-gb GB] [--dry-run] [--yes]   # one-time patents cache
```
`top` and `verify` also take `--category C`, `--search TEXT`, `--all` (include
skipped/dead) and `--starred` (starred only). `archived status ID starred` still works: it is
`archived star ID` (the status stays). `--budget-min` / `--budget-max` take US dollars (`500`, `1,000`, `$250`); the
old `--budget` is refused with a usage error (exit 2) that names the new flags. Exit codes:
0 ok, 1 error (incl. source unavailable), 2 bad usage, 3 a part or package is missing.

## Server (`server.py`, bind 127.0.0.1)

- `GET /` -> `web/index.html`
- `GET /api/board?include_hidden=0` -> board rows. Optional `budget_min` / `budget_max`
  (USD, inclusive) filter the rows like the ranker does (either bound drops unknown cost);
  `starred_only=1` keeps starred rows only (skipped/dead still need `include_hidden=1`);
  rows stay in id order. A bad bound, or the old `budget` param, is a 422.
- `GET /api/weights` -> `{base, boosts, rank_fields, options, difficulty, sources, source_labels, categories}`
  (+ `cheapness`, `achievable`, `conditional_boosts`, `explain`, `hidden_statuses`, `rounding`; `budget_limit_usd` is gone)
- `GET /api/counts`
- `GET /api/history?source=math,physics&from=&to=&undated=0&q=&hunt=0&offset=0&limit=200` -> every kept record,
  oldest first, with counts per source and era (`hunt=1`: only what passes `hunt.py`); `GET /api/project/{id}` -> one kept record, scored or not
- `POST /api/status {id, status, note?}` -> `{id, status, note, starred}`. Status `starred` is
  an alias: it sets the star and leaves the status unchanged.
- `POST /api/star {id, starred}` (starred a JSON boolean) -> `{id, status, note, starred}`;
  404 for an unknown id, 422 for a bad body
- `POST /api/find-more {source?, limit?, max_calls?}` -> runs the pipeline in a
  background task; `GET /api/jobs/{id}` for progress
- `GET /api/brief/{id}` -> writes + returns the brief markdown
- `POST /api/export-starred` -> writes `findings/starred.md` (every starred project, whatever its
  status)
- Extras: `GET /api/jobs` (recent jobs, so a reloaded page resumes), `?format=json`
  on `/api/brief/{id}`. Local-only guards: Host must be 127.0.0.1/localhost, no
  cross-site `/api/` requests, JSON-only same-origin POSTs, strict CSP.

## UI (`web/index.html`): a leaderboard with a filter, and a page per project

`docs/mockup.html` (board + filter) and `docs/mockup-detail.html` (project page) are the
approved mockups, with fake rows; where they differ, this section wins.
- Dark only (`#111` / `#e6e6e6` and greys), no light mode or theme toggle. Monospace,
  1px lines, no rounded corners, shadows, gradients, colour accents, icons or emoji,
  no popups. Buttons keep their 1px border. Wordmark `archived_`, search at top right.
- Filter frame (the one outlined box on the page), one row each: search | show (`laptop only`,
  `only the hunt`, `starred only`) | topics | category (only when one topic is picked) | `more`,
  closed at first: rank by (pick any; none = best overall) | level (pick any) | years from / to |
  budget $min / $max. Closed, the `more` line names what is set in it. `laptop only` keeps the rows
  `needs.py` calls `laptop`. An empty budget field means no limit;
  a bound hides unknown cost and is sent as `budget_min` / `budget_max`. Budget fields
  take whole dollars up to $99,999 (`$` and `,` are fine, cents are dropped); anything
  else is refused, never rewritten into another number. Topic and level boxes start ticked;
  unticked = off the list, and `all`/`none` flips a row. `only the hunt` (on by default) keeps
  what passes `hunt.py`, mirrored in the page: worth winning 50+, crowded 75 or
  less (under 30 on solvable now the row stays, tagged `LATER`); a starred or marked row stays, and search and `starred only` reach past it. The line above
  the list says `N hidden by the hunt · show them`. Rows with one title and one source fold into
  the best one. A `starred only` checkbox (under search) keeps starred projects only. Esc in a
  field undoes the edit. The frame's bottom line says `nothing set` or `N set · reset`. Filters persist
  in localStorage. `/` focuses search.
- Columns: # | SCORE | PROJECT | SOURCE (`source · year`) | LEVEL | COST | PAYOFF.
  Approximate years show as `~1700` with the source wording on hover. The SCORE header
  and the status line carry `/api/weights` `explain` (`ranking.SCORE_EXPLAIN`) as a tooltip.
- Each row ends in a star toggle (`☆` off, dim / `★` on, no box, `aria-pressed`,
  `aria-label="star"`) that posts `/api/star` and never opens the project page. `NEXT` and
  the large row 1 style go to the first row whose status is not solved, skipped or dead
  (`models.NOT_NEXT_STATUSES`), as in `archived top`.
- No box, border or outline around any project row, row 1 included (it is larger and
  tagged `NEXT`). Each row is one `<a href="#/p/ID">`: a click anywhere on it, or Enter,
  opens the project page. Hover shows only a faint background and a title underline;
  keyboard focus only the title underline (no tint on an opened or focused row). Row 1's
  title wraps to two lines before it is cut.
  Re-rank instantly in the browser on any change.
- Project page (`#/p/ID`, Esc or `← board` goes back to the same scroll spot, also after
  a reload; focus returns to the row, or the row now in its place if it left the board): title,
  meta line, big score; WHAT IT IS (the summary; when it is empty, the excerpt under a
  dim `from the source` label; nothing is invented), WHY NOBODY DID IT, FIRST TEST,
  SCORES (an `achievable` bar first, a dash and a dim `est. from solvable now` when the card has
  none, then the sub-score bars), SOURCE (record link, prior-art links: Google Patents / GitHub / Scholar
  searches built from the title), STATUS (new / working / solved / skip /
  dead + private note; the star is its own toggle next to the title), then `SOLVE BRIEF` and `copy text` (copies the brief markdown,
  shows `copied`), then `show evidence` (folded by default; empty values and the run's
  `call` telemetry are left out). Links come only from verified sources, URL code
  signals and the record's own link, matched exactly (only the host's case, a trailing
  slash and the fragment may differ).
- Footer: `N scanned · N ranked · findings/ is private`, `N unscored · score`,
  `N starred · export`, and `FIND MORE`; job progress on its own line under it. One job
  at a time: a second click while a job starts or runs does nothing.
- Escape every string from the API (no innerHTML with raw data).

## Sources

All sources: real data only; network calls behind `fetch`; `import_file` for
offline bulk files; tests use small fixtures (no network). A polite generic
User-Agent: `archived/0.1 (personal research index)`. Respect robots.txt and rate
limits. If a source needs credentials that are missing, raise `SourceUnavailable`
with the exact setup step.

- **patents**: Google Patents Public Data on BigQuery
  (`patents-public-data.patents.publications`, `country_code='US'`, grant date
  1870-1995), two stages: cheap metadata query filtered by CPC prefixes per category
  + title keywords, then `description_localized` only for candidates. Always dry-run,
  enforce `maximum_bytes_billed` from `ARCHIVED_BQ_MAX_GB`. Categories: cooling,
  water, storage, agri, materials, wild. Deny classes (drugs, organic chemistry,
  business methods, pure software). Pre-1970 patents have no abstract: excerpt from
  OCR description/claims. `import_file` accepts CSV/JSON/JSONL/Parquet with
  documented columns. Link from the stored publication number only.
  - **Compact cache** (optional, `archived/sources/patents_cache.py`):
    `archived patents build-cache` runs ONE `CREATE OR REPLACE TABLE ... CLUSTER BY
    grant_date AS SELECT` from the public table with the source's exact scope
    (`patents.scope_where`: US, kind A, grant date 1870-01-01..1995-12-31). Columns:
    `publication_number, grant_date, filing_date, priority_date, title` (English),
    `cpc_codes` (ARRAY<STRING>), `cpc_first`, `abstract` (the English abstract) and
    `description` (`SUBSTR(..., 1, 6000)` of the English description): the same text, from the
    same SQL expressions, that the public text stage reads (`DESCRIPTION_CHARS`). Cost guard:
    the SELECT is always dry-run first and printed at $6.25/TiB (first 1 TiB/month free);
    refuse above `--max-gb` (default `ARCHIVED_BQ_MAX_GB`); y/N confirmation unless `--yes`
    (refuse when stdin is not a TTY); the job's `maximum_bytes_billed` = dry run + 10%, never
    above `--max-gb`; `--dry-run` prints the estimate and the SQL and creates nothing. Exit 1
    when it refuses. A GB cap (`--max-gb` or `ARCHIVED_BQ_MAX_GB`) must be a finite number above
    0 whose bytes fit an INT64 (`inf`, `nan`, `1e300` are refused: exit 2 for the flag, exit 1
    "source unavailable" for the env value, as for any bad env value).
  - `ARCHIVED_BQ_CACHE_TABLE=project.dataset.table`: when set, `fetch` runs one query on that
    table with the same stage-1 filters and cursor (dry-run first, capped by
    `ARCHIVED_BQ_MAX_GB`) and builds the records from its `abstract` and `description` exactly
    as the public path does: the same records, excerpts and links. No claims stage (a patent with
    neither text gets no excerpt). A table built by older code (a `text` column) is refused with
    the rebuild step. Unset: the public two-stage fetch, unchanged. `source_state.last_fetch.table`
    is `cache` or `public`.
- **ciphers**: historical unsolved ciphers / encrypted documents. Real sources only
  (e.g. Wikipedia category/list pages via the MediaWiki API, public cipher archives).
  Code signals: has_wikipedia, prize_usd if a documented prize exists, length.
- **prizes**: open cash prizes for old, still-unsolved problems (e.g.
  erdosproblems.com lists problems with prize amounts and years). Respect each
  site's terms. Code signals: prize_usd, year_posed, has_wikipedia.
- **math**: open Erdős problems without a prize, from the dataset prizes uses. Finite-computation
  ones first, then the least discussed; famous conjectures are left out. Then the Kourovka Notebook
  (`sources/kourovka.py`, one arXiv page): every problem it does not mark as solved, oldest first, with the
  year of its issue. A problem with an AI answer nobody has confirmed is stored but not scored. Once all
  are in, the page is read again after 30 days.
- **old reports** (`sources/oldreports.py`, inside physics and astronomy): OSTI.gov abstracts from 1940 to
  1975. One sentence must say something went unexplained, about nature, and not be a puzzle the same
  report solves. Requests go one at a time.
- **physics**, **medical** (stored as `medicine`): articles in fixed Wikipedia categories (`sources/wikitopics.py`), with the
  sentence that says why the question is open. Years are read from the article or its categories, else
  unknown. Medical also has `picks`, major diseases named one by one; each is queued once. It is desk research on published data only: nothing that needs testing on people.
- **languages**: undeciphered scripts, their inscriptions and extinct languages nobody can place, from
  Wikipedia. `year` is the age of the writing, or when the language was last spoken or first recorded.
- **astronomy**: old reports about the sky, Wikipedia's open problems, then the plates. The old source
  name `skyplates` is an alias, and a database that still has it is moved over when opened.
  **Plates** (`sources/skyplates.py`): Harvard DASCH (century of scanned plates). v1 is catalog-level only:
  whatever machine-readable candidate lists DASCH or its papers publish (no image
  processing). If nothing is reachable without keys, ship `import_file` + a verified
  seed and say so in the README.
