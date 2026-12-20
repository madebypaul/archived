# archived: build spec (v1)

archived is an **index only**: a private, local leaderboard of old problems that
modern tools can now solve. It finds candidates, scores them, ranks them and
tracks what you did with them. **It does not solve anything.** Solving happens in
a normal Claude Code session, started from a SOLVE brief that archived exports.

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
  models.py            shared contracts (DONE, do not change casually)
  sources/base.py      Source ABC (DONE)
  sources/__init__.py  registry (DONE)
  config.py            core: env/.env loading, findings dir, reminder text
  db.py                core: SQLite schema + API below
  ranking.py           core: weights/filters/tie-breaks in Python (CLI + tests)
  brief.py             core: SOLVE brief markdown export
  cli.py, __main__.py  core: CLI below
  pipeline/            scoring: stages, scorers (backends), prompts, verify
  server.py            ui: FastAPI app
  web/index.html       ui: the single-file leaderboard
  sources/patents.py   source agent        sources/ciphers.py   source agent
  sources/prizes.py    source agent        sources/skyplates.py source agent
  sources/data/*.json  verified seed files (source agents)
tests/                 each owner tests its own part (pytest, no network by default)
```

Python 3.11+, stdlib `sqlite3`, FastAPI + uvicorn, httpx, `anthropic` SDK,
python-dotenv. Optional extras: `google-cloud-bigquery`, `pyarrow`.

## Database (`findings/archived.db`)

Tables:
- `projects(id INTEGER PK, source, source_id, title, year, link, excerpt, category,
  extra_json, drop_reason NULL, fetched_at, UNIQUE(source, source_id))`
- `scores(id PK, project_id FK, <SCORE_FIELDS> INTEGER 0-100, cost_usd, difficulty,
  payoff, why_it_died, what_changed, why_line, first_test, physics_risk,
  obvious_combination INTEGER, evidence_json, model, prompt_version, stage, scored_at)`
- `my_status(project_id PK FK, status, note, updated_at)`
- `source_state(source PK, state_json, updated_at)`
- `runs(id PK, started_at, command, max_calls, calls_used, notes)`

`db.py` API (used by pipeline, server, cli):
```python
connect(path: Path | None = None) -> sqlite3.Connection   # creates findings/ + schema
upsert_project(conn, rec: RawRecord, drop_reason: str | None = None) -> tuple[int, bool]  # (id, is_new)
get_project(conn, project_id: int) -> dict | None
projects_to_score(conn, prompt_version: str, limit: int, source: str | None = None) -> list[dict]
save_score(conn, card: ScoreCard) -> int
latest_score(conn, project_id: int) -> dict | None
board(conn, include_hidden: bool = False) -> list[dict]     # see board row below
set_status(conn, project_id: int, status: str, note: str | None = None) -> None
get_source_state(conn, source: str) -> dict
set_source_state(conn, source: str, state: dict) -> None
start_run(conn, command: str, max_calls: int) -> int
add_calls(conn, run_id: int, n: int = 1) -> int            # returns calls used so far
counts(conn) -> dict                                        # scanned, dropped, scored, ranked
```

`source_state` also holds one reserved row, `_pipeline` (pending Message Batches);
it is not a source and the server/UI ignore it.

`RawRecord.year`: BCE years are negative ints (`-1800` = 1800 BCE); `None` = the
source states no year. Displays write them as `1800 BCE`.

Board row (one per non-dropped project that has a scorecard):
```json
{"id": 1, "source": "patents", "source_label": "PATENT", "source_id": "US-1781541-A",
 "title": "...", "year": 1930, "link": "https://...", "excerpt": "...", "category": "cooling",
 "solvable_now": 80, "proof": 70, "payout": 40, "ownable": 50, "recognition": 30,
 "impact": 60, "crowded": 20, "cost_usd": 140, "difficulty": "easy", "payoff": "build",
 "why_it_died": "MISSING_ENABLER", "what_changed": "...", "why_line": "...",
 "first_test": "...", "physics_risk": "...", "obvious_combination": false,
 "evidence": {}, "stage": "llm", "model": "claude-haiku-5-5",
 "status": "new", "note": null}
```

## Ranking (`ranking.py`, mirrored in JS from `/api/weights`)

- Fields: `models.RANK_FIELDS`. `uncrowded = 100 - crowded`.
  `cheapness = clamp(200 - 50*log10(cost_usd), 0, 100)`: 100 at $100 or less
  (cost <= 0 -> 100), 50 at $1,000, 0 at $10,000+; unknown cost -> 50.
  `/api/weights` carries the constants (`cheapness.at_1usd`, `per_decade`, `unknown`)
  and the server adds each row's exact Python `cheapness` to `/api/board` rows, so the
  browser ranks with the same float.
- Selected options (any combination of `models.RANK_OPTIONS`, empty = overall):
  `weights = BASE_WEIGHTS + sum(RANK_BOOSTS[opt])`.
  `score = round_half_up(sum(w*v) / sum(w))` where `round_half_up(x) = floor(x + 0.5)`
  (the same as JS `Math.round`; Python's banker's `round()` is NOT used).
- `patent` selected and `obvious_combination` true -> `ownable` halved before scoring.
- Ties: higher `proof`, then lower `cost_usd` (unknown last), then title A-Z.
- Filters: `sources` (set), `years` (from, to inclusive; unknown year excluded only
  when a range is set), `difficulty` (set), `budget` (`<1k`: cost <= 1000 or unknown;
  `any`), `category` (only when exactly one source is selected), text search over
  title/why_line/excerpt. Hidden statuses (`skipped`, `dead`) excluded unless asked.
- The filters dict (CLI -> `run_verify` -> `rank`, and `ranking.make_filters`) has the keys
  `sources`, `years` `(from, to)`, `difficulty`, `budget` (`"<1k"` | `"any"`), `category`,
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
   JSON, strict schema). Code signals from `source.code_signals` are given to the
   model as facts and stored in evidence. Default model `claude-haiku-5-5`, low effort.
   A `None` code signal means unknown (never 0 or false); a non-USD prize has
   `prize_usd = None` plus `prize_amount` and `prize_currency` (no invented exchange rate).
3. **verify** (`archived verify --top 10 [filters]`): a Sonnet 5.5 agent with web
   search checks the top N for the chosen filters: crowded, recognition, prize
   reality, prior art, difficulty. Writes a new card with `stage="verified"` and the
   evidence URLs it actually found. Never touches `projects.link`.

Scorer backends (`ARCHIVED_SCORER`):
- `anthropic`: official `anthropic` Python SDK (`claude-haiku-5-5`; optional Message
  Batches for big runs). Read the bundled claude-api skill docs before writing code.
- `claude-cli`: shells out to `claude -p --model <model> --output-format json` so
  scoring uses the user's Claude subscription. Validate the JSON strictly.
- `ollama`: local model via `OLLAMA_URL` (`/api/chat` with `format` = JSON schema).
- `none`: code-only scorecard (stage `code`) from code signals with conservative
  defaults, so the board works with no AI at all.

`PROMPT_VERSION` constant; bump it when the rubric changes.

## CLI

```
archived find-more [--source S] [--limit 100] [--max-calls 25]   # fetch -> stages 0-2
archived import --source S FILE [--max-calls 25]                  # local bulk file -> stages 0-2
archived score [--source S] [--max-calls 25]                       # (re)score unscored records
archived verify [--top 10] [--rank-by money,recognition] [...filters]
archived top [--n 10] [--rank-by ...] [--source ...] [--years 1800-1950] [--difficulty easy,medium] [--budget 1k|any]
archived brief ID                                                  # findings/briefs/<id>-<slug>.md
archived export-starred                                            # findings/starred.md
archived serve [--port 8787]                                       # 127.0.0.1 only
archived status ID STATUS [--note TEXT]                            # extra: star/skip/working/solved/dead
archived counts                                                    # extra: scanned/dropped/scored/ranked
archived patents build-cache [--project P] [--dataset archived_cache] [--table patents_compact]
                             [--location US] [--max-gb GB] [--dry-run] [--yes]   # one-time patents cache
```
`top` and `verify` also take `--category C`, `--search TEXT` and `--all` (include
skipped/dead). Exit codes: 0 ok, 1 error (incl. source unavailable), 2 bad usage,
3 a part or package is missing.

## Server (`server.py`, bind 127.0.0.1)

- `GET /` -> `web/index.html`
- `GET /api/board?include_hidden=0` -> board rows
- `GET /api/weights` -> `{base, boosts, rank_fields, options, difficulty, sources, source_labels, categories}`
- `GET /api/counts`
- `POST /api/status {id, status, note?}`
- `POST /api/find-more {source?, limit?, max_calls?}` -> runs the pipeline in a
  background task; `GET /api/jobs/{id}` for progress
- `GET /api/brief/{id}` -> writes + returns the brief markdown
- `POST /api/export-starred` -> writes `findings/starred.md`
- Extras: `GET /api/jobs` (recent jobs, so a reloaded page resumes), `?format=json`
  on `/api/brief/{id}`. Local-only guards: Host must be 127.0.0.1/localhost, no
  cross-site `/api/` requests, JSON-only same-origin POSTs, strict CSP.

## UI (`web/index.html`): a leaderboard with a filter, nothing else

Match `docs/mockup.html` (sample rows there are fake; the real page reads the API).
- Monochrome, monospace, 1px borders, no gradients, no popups, lots of space.
  Dark default `#111` / `#e6e6e6`; tiny moon toggle for light. Wordmark `archived_`.
- Filter lines (text toggles): rank by (pick any) | source | years from-to |
  difficulty (pick any) | budget | category (only when one source is picked).
  Filters persist in localStorage. `/` focuses search.
- Columns: # | SCORE | PROJECT | YEAR | SOURCE | LEVEL | WHY | COST | PAYOFF.
- Row 1 boxed and tagged `NEXT`. Re-rank instantly in the browser on any change.
- Click a row to expand: source id + link, excerpt, why it died + what changed,
  physics risk, first test, prior-art links (Google Patents / GitHub / Scholar
  searches built from the title), evidence, star / skip / working / solved / dead,
  private note, SOLVE (brief).
- Footer: `N scanned · N ranked · findings/ is private` and `FIND MORE (next 100)`.
- Escape every string from the API (no innerHTML with raw data).

## Sources

All sources: real data only; network calls behind `fetch`; `import_file` for
offline bulk files; tests use small fixtures (no network). A polite generic
User-Agent: `archived/0.1 (personal research index)`. Respect robots.txt and rate
limits. If a source needs credentials that are missing, raise `SourceUnavailable`
with the exact setup step.

- **patents**: Google Patents Public Data on BigQuery
  (`patents-public-data.patents.publications`, `country_code='US'`, grant date
  1880-1995), two stages: cheap metadata query filtered by CPC prefixes per category
  + title keywords, then `description_localized` only for candidates. Always dry-run,
  enforce `maximum_bytes_billed` from `ARCHIVED_BQ_MAX_GB`. Categories: cooling,
  water, storage, agri, materials, wild. Deny classes (drugs, organic chemistry,
  business methods, pure software). Pre-1970 patents have no abstract: excerpt from
  OCR description/claims. `import_file` accepts CSV/JSON/JSONL/Parquet with
  documented columns. Link from the stored publication number only.
  - **Compact cache** (optional, `archived/sources/patents_cache.py`):
    `archived patents build-cache` runs ONE `CREATE OR REPLACE TABLE ... CLUSTER BY
    grant_date AS SELECT` from the public table with the source's exact scope
    (`patents.scope_where`: US, kind A, grant date 1880-01-01..1995-12-31). Columns:
    `publication_number, grant_date, filing_date, priority_date, title` (English),
    `cpc_codes` (ARRAY<STRING>), `cpc_first`, `text` (`LEFT(..., 2000)` of the English
    description, else of the English abstract), `text_source` (`description` | `abstract` |
    NULL), `has_abstract`. Cost guard: the SELECT is always dry-run first and printed at
    $6.25/TiB (first 1 TiB/month free); refuse above `--max-gb` (default
    `ARCHIVED_BQ_MAX_GB`); y/N confirmation unless `--yes` (refuse when stdin is not a TTY);
    the job's `maximum_bytes_billed` = dry run + 10%, never above `--max-gb`; `--dry-run`
    prints the estimate and the SQL and creates nothing. Exit 1 when it refuses.
  - `ARCHIVED_BQ_CACHE_TABLE=project.dataset.table`: when set, `fetch` runs one query on that
    table with the same stage-1 filters and cursor (dry-run first, capped by
    `ARCHIVED_BQ_MAX_GB`), maps `text` to the description or abstract per `text_source`, keeps
    `has_abstract` from the table, and returns records of the same shape and links. No claims
    stage. Unset: the public two-stage fetch, unchanged. `source_state.last_fetch.table` is
    `cache` or `public`.
- **ciphers**: historical unsolved ciphers / encrypted documents. Real sources only
  (e.g. Wikipedia category/list pages via the MediaWiki API, public cipher archives).
  Code signals: has_wikipedia, prize_usd if a documented prize exists, length.
- **prizes**: open cash prizes for old, still-unsolved problems (e.g.
  erdosproblems.com lists problems with prize amounts and years). Respect each
  site's terms. Code signals: prize_usd, year_posed, has_wikipedia.
- **skyplates**: Harvard DASCH (century of scanned plates). v1 is catalog-level only:
  whatever machine-readable candidate lists DASCH or its papers publish (no image
  processing). If nothing is reachable without keys, ship `import_file` + a verified
  seed and say so in the README.
