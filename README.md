# archived

A private, local index of old problems that modern tools may now solve: expired
patents, unsolved ciphers, lost languages, open mathematics, prize problems, physics and
astronomy nobody could explain, and open medical questions. The best ones are the forgotten
ones: written down decades ago, left open, and within reach of today's tools.

- It **finds** candidates, **scores** them, **ranks** them and tracks what you did.
- It **does not solve** anything. Solving happens separately, started from a SOLVE
  brief (`archived brief ID`).
- It has two ways in: the **board** (what is worth trying, best first) and the **history**
  view (every record kept, scored or not, oldest first, by era or by the years you type).
- Vision and what comes next: [docs/ROADMAP.md](docs/ROADMAP.md). Project rules:
  [docs/RULES.md](docs/RULES.md).
- Full design and contracts: [docs/SPEC.md](docs/SPEC.md). UI reference: the approved
  mockups [docs/mockup.html](docs/mockup.html) (board and filter) and
  [docs/mockup-detail.html](docs/mockup-detail.html) (project page); their rows are fake
  samples, and the SPEC's UI section wins where they differ.

## Privacy rule

- Everything private lives in `findings/` (gitignored): database, caches, downloads,
  imports, briefs, exports, notes.
- `findings/ stays private until any provisional patent is filed. Old patents are
  public; your improvement is the secret.` (printed at every CLI start)
- Nothing is deleted: junk stays in the DB with a `drop_reason`; old scorecards stay.
- `archived backup` and `archived export` write local files only; neither uploads anything.
- Requests send only `User-Agent: archived/0.1 (personal research index)`. No
  personal details go into any request.
- Scraped text is untrusted data: escaped in the UI, never executed, and the scorer
  is told it is data, not instructions.

## Install

- Python 3.11+.
- `pip install -r requirements.txt` (or `pip install -e ".[dev,parquet,bigquery]"`).
- Run it as `archived ...` (after `pip install -e .`) or `python3 -m archived ...`.
- Tests: `pytest` (no network; about 670 tests).

## .env

- `cp .env.example .env`, then fill in what you use. Every value is optional.
- Real environment variables win over `.env`.
- Main keys: `ARCHIVED_SCORER`, `ARCHIVED_SCORE_MODEL` and `ARCHIVED_VERIFY_MODEL`
  (default: the small, cheap model named in `archived/pipeline/provider.py`), the API key,
  `OLLAMA_URL` / `OLLAMA_MODEL`, `GOOGLE_CLOUD_PROJECT`, `ARCHIVED_BQ_MAX_GB`,
  `ARCHIVED_BQ_CACHE_TABLE` (see "One-time BigQuery cache"), `ARCHIVED_FINDINGS_DIR`
  (default `./findings`).
- Tuning keys (commented in `.env.example`): `ARCHIVED_SCORE_EFFORT` (low),
  `ARCHIVED_VERIFY_EFFORT` (medium), `ARCHIVED_CLI_BIN`, `ARCHIVED_BATCH`
  (auto|off), `ARCHIVED_BATCH_MAX_WAIT` (3600 s), `ARCHIVED_PATENT_CATEGORIES`,
  `ARCHIVED_WIKI_MIN_INTERVAL` (6.5 s), `ARCHIVED_DECODE_MIN_INTERVAL` (3 s),
  `ARCHIVED_VERIFY_MAX_TURNS` (5, `cli` verify), `ARCHIVED_VERIFY_MAX_USD`
  (1.00 per record, `cli` verify), `DASCHLAB_API_KEY`.

## Scorer setup (`ARCHIVED_SCORER`)

| backend | what it uses | setup |
|---|---|---|
| `cli` | a subscription, through the service's command-line tool (all its tools off, nothing saved) | install the tool and log in once; set `ARCHIVED_CLI_BIN` if it is not on PATH or in `~/.local/bin` |
| `api` | the service's SDK; batches for runs over 100 records | set the API key |
| `ollama` | a local model at `OLLAMA_URL` (`/api/chat`, JSON schema) | optional: `ollama pull llama3.1:8b` |
| `none` | code-only cards from code signals, conservative defaults | nothing; the board works with no AI |

- Unset = auto: `api` if a key is set, else `cli` if the command is found, else `none`.
- `archived/pipeline/provider.py` is the one file that names the service: its command, default
  model, key variables and package. The names `ARCHIVED_SCORER` used before still work.
- Ollama is also the optional stage-1 junk check: it runs whenever `OLLAMA_URL`
  answers, only for borderline records.
- `archived verify` needs web search: `api` or `cli` only.
- Every model call counts toward `--max-calls` (default 25 per run, all stages).
  A `cli` verify is one session per record: each of its turns counts.
  The session gets `--max-turns` (at most `ARCHIVED_VERIFY_MAX_TURNS`, never more than
  the calls left) and `--max-budget-usd`; turns it did not use are given back.

## BigQuery setup (patents live fetch)

- `pip install google-cloud-bigquery`
- Create or pick a Google Cloud project with the BigQuery API on; set
  `GOOGLE_CLOUD_PROJECT=<project-id>` in `.env`. Queries bill to it (1 TB/month free).
- `gcloud auth application-default login` (or point `GOOGLE_APPLICATION_CREDENTIALS`
  at a service-account key).
- Table: `patents-public-data.patents.publications`, US utility grants 1870-1995.
- Every query is dry-run first; `ARCHIVED_BQ_MAX_GB` (default 900) caps one whole
  fetch, and each job carries `maximum_bytes_billed`.
- Cost warning: stage 2 reads `description_localized`, and BigQuery bills whole
  columns, so one fetch can scan hundreds of GB. Fetch big batches, and start with a
  small `ARCHIVED_BQ_MAX_GB` to see the dry-run numbers.
- To make every later fetch cheap, build the one-time cache below.
- No BigQuery? Import bulk files instead (see the source table below).

## One-time BigQuery cache (patents)

Every FIND MORE on the public table reads `description_localized`, which BigQuery bills
as a whole column. The cache pays that once: one `CREATE OR REPLACE TABLE ... AS SELECT`
copies the patents source's scope (US, kind A, granted 1870-1995) into a small table in
your own project, and later fetches read only that table.

- Cost: the build is billed once at BigQuery on-demand prices, $6.25 per TiB scanned (the
  first 1 TiB per month is free). The command always dry-runs first (free) and prints the
  exact bytes and dollars before anything is billed. The table is then billed as normal
  BigQuery storage (small at this size). It has **not** been run against real BigQuery yet,
  so treat the dry-run number as the real one.
- Steps (after the BigQuery setup above):

  ```
  archived patents build-cache --dry-run       # free: bytes, $ estimate and the SQL; creates nothing
  archived patents build-cache --max-gb N      # N = what the dry run suggests; asks y/N, then builds
  ```

  Then add the line it prints to `.env`:
  `ARCHIVED_BQ_CACHE_TABLE=<project>.archived_cache.patents_compact`.
- Options: `--project` (default `GOOGLE_CLOUD_PROJECT`), `--dataset` (default
  `archived_cache`, created if needed), `--table` (default `patents_compact`), `--location`
  (default `US`, where the public data lives), `--max-gb` (default `ARCHIVED_BQ_MAX_GB`),
  `--dry-run`, `--yes`.
- Guard: it refuses if the estimate is over `--max-gb`, asks y/N before billing (`--yes`
  skips it; with no terminal and no `--yes` it refuses), and the job carries
  `maximum_bytes_billed` = dry run + 10%, never above `--max-gb`. Exit 1 = refused or
  cancelled, nothing created. Re-running replaces the table and is billed again.
- The table: `publication_number`, `grant_date`, `filing_date`, `priority_date`, `title`
  (English), `cpc_codes`, `cpc_first`, `abstract` (English) and `description` (the first 6000
  characters of the English description, the same text the public fetch reads); clustered by
  `grant_date`.
- With `ARCHIVED_BQ_CACHE_TABLE` set, a patents fetch is ONE query on the cache: the same
  category, deny-class and title filters, the same cursor, the same records and Google
  Patents links, dry-run first and capped by `ARCHIVED_BQ_MAX_GB`. The one difference: there
  is no claims fallback for a patent with neither an abstract nor a description. Unset it to go
  back to the public table.
- A cache built by an older archived (it has a 2000-character `text` column) is refused with
  the rebuild step: run `archived patents build-cache` again (billed once more).
- If your project uses BigQuery capacity (slot) pricing, the dollar estimate does not apply.

## CLI

```
archived find-more [--source S] [--limit 100] [--max-calls 25]   fetch new records -> stages 0-2
archived import --source S FILE [--max-calls 25]                  local bulk file -> stages 0-2
archived score [--source S] [--max-calls 25]                       score records with no current card
archived score --top N [--rank-by ...] [filters] [--max-calls 25]  re-score only the top N rows that lack `achievable`
archived retitle --source patents      recompute derived patent titles and queue keys (code only)
archived backup [--to FOLDER]          a dated copy of the whole private database (notes and scores too)
archived export [--to FOLDER] [--scores]  the public record as JSON + CSV, no notes or stars
archived compact-db                    shrink dropped rows to a few fields, VACUUM (code only)
archived verify [--top 10] [--rank-by ...] [filters] [--max-calls 25]   web-check the top N
archived top [--n 10] [--rank-by money,recognition] [--source ...] [--years 1800-1950]
             [--difficulty easy,medium] [--budget-min USD] [--budget-max USD]
             [--category C] [--search TEXT] [--all] [--starred]
archived brief ID                     findings/briefs/<id>-<slug>.md (the SOLVE brief)
archived export-starred               findings/starred.md (every starred project, any status)
archived serve [--port 8787]          the leaderboard on http://127.0.0.1:8787 (local only)
archived status ID STATUS [--note T]  new | skipped | working | solved | dead
archived star ID [--off]              star (or unstar) a project; its status stays
archived counts                       scanned | dropped | scored | ranked (+ how many wait for a score)
archived patents build-cache [--project P] [--dataset D] [--table T] [--location US]
                             [--max-gb GB] [--dry-run] [--yes]   one-time compact BigQuery table (above)
```

- `--source` takes `math`, `physics`, `astronomy`, `medical`, `ciphers`, `languages`, `prizes`,
  `patents`. The medical source is stored as `medicine`; both names work, and so does the old
  name `sky plates` for astronomy. On `top`/`verify` it can repeat or be a comma list. Without
  it, `find-more` splits `--limit` across all sources but patents and skips the unreachable
  ones, and `score` leaves patents out too. Patents come only when named.
- `--rank-by`: `overall`, `money`, `patent`, `recognition`, `cheapest`, `impact` (any mix).
- `--years`: `1800-1950`, `1900-`, `--years=-1950` (up to 1950), `1900`;
  BCE as `500BCE-1950` or `--years=-500..1950`.
- `--budget-min 100 --budget-max 1000` keeps costs from $100 to $1,000 (both inclusive; text
  like `1,000` or `$250` works; min > max is swapped). Either flag hides rows whose cost is
  unknown; with neither, every row stays. The old `--budget 1k` is refused (exit 2).
- `--all` shows skipped/dead too. `--starred` keeps starred projects only (add `--all` for
  starred ones you skipped or marked dead).
- The star is a flag beside the status, so a project can be `working` and starred.
  `archived status ID starred` (the old status) still works: it stars the project and leaves
  its status as it was. `POST /api/star {id, starred}` does the same from the board.
- Exit codes: 0 ok, 1 error (a run that reports an error, a malformed import file, a
  source unavailable), 2 bad usage, 3 missing part/package.

## Icon

The mark is a 1px frame with a block cursor, on a 16x16 pixel grid in `archived/icon.py`.
That one grid makes the tab icon (inlined in `web/index.html`) and `archived/web/archived.ico`
(16 to 256 px; served at `/favicon.ico`). For a Windows desktop shortcut, point its icon at
`archived\web\archived.ico`. After changing the grid, run `python -m archived.icon`.

## Only the hunt

- The board opens on the hunt: projects worth winning (money, credit or use at 50 or more) that are
  not crowded (75 or less), however hard. Old patents count on money alone. The rule is in
  `archived/hunt.py`; it never changes a score.
- `LATER` marks the ones today's tools barely move (solvable now under 30). They stay for the day a
  stronger model comes along, and rank low until then.
- The line above the list says how many are hidden; `show them`, or unticking `only the hunt`,
  lists everything. What you starred or marked always stays, and search reaches every project.
- A topic or level that is unticked is off the list. Near-copies (one title, one source) fold
  into the best one.
- `laptop only` keeps what can be done at a desk: data, code, scans or reading, nothing to build or
  buy. Every project page says which it is: a laptop, hands-on (something to build or measure at
  home) or a lab (samples, patients, big instruments). The rule is in `archived/needs.py`; it is a
  guess from the words of the first test, and it never changes a score.
- Rank by, level, years and budget sit under `more`. Closed, its line names whatever is set there.

## History view

- The `history` link on the board opens every record kept, scored or not, oldest first. Type a
  year or two in the boxes, or pick an era; search, the sources and `only the hunt` narrow it too.
- `GET /api/history?source=math,physics&from=&to=&undated=0&q=&hunt=0&offset=0&limit=200` serves it, and
  `GET /api/project/{id}` serves one record. Read only: no model calls, no network.

## Backup and export

- Everything is in one file, `findings/archived.db`. `archived backup` copies it safely while
  the app runs, to `findings/backups/` or to the folder `--to` names (a USB drive, say). It
  refuses a OneDrive folder.
- `archived export` writes what a public site could be built from: title, year, category, link
  and excerpt of every kept record, as JSON and CSV. Notes, stars and statuses are never in it.
  Scores are left out unless you add `--scores`: they are the leads, so keep that file private.
- A public site must credit its sources: Wikipedia excerpts are CC BY-SA 4.0 (link the article
  and the licence, share alike); the historic patent claims dataset is CC BY 4.0. Check the
  terms of every other source first.

## Scoring pipeline

- **Stage 0, code (free):** the source's `prefilter` plus a global physics gate
  (perpetual motion, over-unity, free-energy, reactionless drives...). Dropped
  records stay in the DB with the reason.
- **Stage 1, ollama (optional):** "is this junk?" for borderline records only.
- **Stage 2, scorecard:** one call per record returns the whole ScoreCard as strict
  JSON (no id or URL fields), with a `market` score (can one person build and sell a
  product, kit or service from it, first?), an `achievable` score (the chance ONE person with
  modern tools and a modest budget gets a verifiable win, not just runs a first test; P vs NP
  scores 0-5, a weekend build of a known mechanism 70-90) and a 2-3 sentence plain-English `summary`
  (what it is, why it might be doable now; URLs removed, about 420 characters at most).
  Payoff is one of `patent?`, `prize`, `name it`, `build`, `sell`. Code signals (prize_usd,
  has_wikipedia, years_open, CPC codes...) go in as facts and are stored in `evidence`, with
  one reason per field.
  `None` in a signal means unknown (the code-only scorer says "unknown", never false or 0).
  Source guidance is constant per kind of record; record values reach the model only as
  escaped data blocks.
- **Stage 3, verify:** `archived verify --top 10` has the model (effort medium) use web search
  to re-check crowded, recognition, prize reality, prior art and difficulty. It writes a
  new `verified` card and keeps only URLs the search actually returned. It never
  touches a record's link.
- Nothing re-runs: records dedupe on `(source, source_id)`; stage 2 skips records whose
  newest card has an accepted prompt version (`ACCEPTED_PROMPT_VERSIONS` in
  `archived/pipeline/prompts.py`: the current `score-v4` and the previous `score-v3`).
- Upgrading keeps your data: opening an older `findings/archived.db` adds the new columns in
  place (old cards get an unknown market and achievable, and an empty summary; the board shows
  their excerpt). An empty `achievable` is read as `solvable_now` when ranking.
  A project with the old `starred` status becomes starred with status `new`, note kept.
  Old cards are NOT re-scored just because the prompt grew a field (that would cost real money for
  rows nobody looks at): `archived score --top 20` gives only the top 20 rows of a ranking their
  `achievable`, and keeps the old cards. A Message
  Batch the old version left pending is still collected for free (as old cards).
- Stage 2 is a queue. `find-more` and `import` score the records they just kept FIRST, then
  the backlog of records with no card yet, and report `unscored_left`; `archived score`, or
  "N unscored · score" in the board's footer, takes the rest. With one source the backlog is
  served in that source's queue order; with no source the sources are interleaved round-robin,
  so 14,000 old patents never starve a new cipher. Patents get a code-only queue key at ingest
  (`extra.queue_bucket` = category and 5-year grant bucket, `extra.queue_priority` rewarding a
  readable claim 1 and specific category keywords), and the patent backlog is served round-robin
  over the buckets, best priority first, then `sha256(source_id)`: deterministic, no randomness.
  `archived retitle --source patents` sets the key on rows imported earlier.
- Patent titles: the Zenodo claims file has no titles. A kept patent without one is labelled from
  its lowest-numbered claim ("Grain-separator (from claim 1)": legal boilerplate removed, OCR-split
  word endings rejoined by a closed table, nothing invented). When nothing readable remains the
  title stays "US 223,815 (untitled in source)". `archived retitle --source patents` redoes this for
  stored rows in place, with no model calls.
- Dropped records keep only source, source_id, title, year, link and the reason (no excerpt, a
  trimmed `extra`); `archived compact-db` does that to old rows and VACUUMs (a real import went
  from 641 MB to about 134 MB). Both commands are code only.
- A record the model refuses is skipped until the prompt version or the model changes; one
  whose output stays invalid goes to the back of the queue and is skipped after 3 runs.
- Re-scoring a verified record keeps its web-verified fields and evidence (verify never pays
  for the same record twice).
- URLs a model writes are never trusted: scorer text has them removed (any `scheme://`, `www.`,
  `//host`, `javascript:`, `data:`, `file:`), and verify text keeps only URLs its searches
  returned. Briefs and the board link only those verified sources and URL code signals from the
  source record; in briefs, model text is escaped so it cannot become a link, image, HTML or
  code span.
- Validation clamps scores to 0-100, normalises choices, retries invalid output once,
  and stops after 3 failed calls in a row.

## Ranking math

- Fields in the mean: `solvable_now, proof, payout, market, ownable, recognition, impact, uncrowded, cheapness`.
- `uncrowded = 100 - crowded`.
- `cheapness = clamp(200 - 50*log10(cost_usd), 0, 100)`: 100 at $100 or less, 50 at
  $1,000, 0 at $10,000+; unknown cost = 50.
- `weights = 1.0 per field + the boosts of every chosen option`:
  money +1 payout and +1 market (prizes and build-and-sell); patent +1 ownable, only for rows
  whose payoff is `patent?`; recognition +1 recognition, +0.5 proof; cheapest +1 cheapness;
  impact +1 impact; overall = no boost.
- Unknown market (cards scored before market existed): market is left out of that row's
  mean, its weight removed from both sums; never counted as 0 or 50.
- `value = sum(w*v) / sum(w)`. **`score = round_half_up(value * f(a) * f(option) for each picked option)`**, `f(x) = 0.05 + 0.95 * x / 100`, where
  `a = achievable` (or `solvable_now` when `achievable` is empty), clamped to 0-100 and
  `round_half_up(x) = floor(x + 0.5)` (identical in Python and the browser). So a project nobody can
  win scores low whatever it pays: "score = value × achievability". Board rows carry the factor as
  `achievable_used`.
- `patent` chosen and `obvious_combination` set: `ownable` is halved first (market is not).
- Ties: higher score, higher `achievable_used`, higher proof, then lower cost (unknown last), then
  title A-Z.
- Filters: sources, years, difficulty, budget min/max (either bound drops unknown cost),
  category (one source only), search (title, why, summary, excerpt, source id), starred only;
  skipped/dead hidden unless asked (starred or not). The UI re-ranks in the browser with the same math
  (it self-checks against Python's results on load).

## Add a source

1. Add the name to `models.SOURCES` and a label to `models.SOURCE_LABELS`.
2. Create `archived/sources/<name>.py` with a `Source` subclass
   (`archived/sources/base.py`): `fetch(limit, state)`, `import_file(path)`,
   `prefilter(rec)`, and optionally `code_signals`, `scoring_context`,
   `default_payoff`, `categories`. End the module with `SOURCE = MySource()`.
3. Real data only: ids and links come from the source record, never from a model.
   Missing credentials or network: raise `SourceUnavailable` with the exact fix.
4. A seed file, if any, goes in `archived/sources/data/<name>_seed.json`, every entry
   with `verified_url` and `verified_on` from a page you actually fetched.
5. Add `tests/test_source_<name>.py` with small fixtures and no network.

## Source status (v1, checked 2026-12-20)

| source | live `fetch` | needs credentials | offline |
|---|---|---|---|
| patents | BigQuery two-stage fetch (metadata by CPC/category, then text for candidates), or one query on the optional compact cache (`archived patents build-cache`, `ARCHIVED_BQ_CACHE_TABLE`). **Not yet run against real BigQuery** (neither the fetch nor the cache build): the SQL follows Google's schema docs. | yes: `GOOGLE_CLOUD_PROJECT` + `gcloud auth application-default login` + `google-cloud-bigquery` | `import` CSV/TSV/JSON/JSONL/Parquet, Google Patents CSV exports, and the Zenodo "U.S. Historic Patent Claims 1836-1975" files (doi:10.5281/zenodo.22309679; tested on the real 1870-1899 file, about 480k patents, ~1.2 GB RAM). No seed. |
| ciphers | works: Wikipedia (MediaWiki API: List of ciphertexts, two "undeciphered" categories, Undeciphered writing systems) + the DECODE database (de-crypt.org, 800 non-decrypted ciphers). Rows the list marks Solved are skipped before they count toward `--limit`; a page naming no cipher, code or script is dropped. Slow on purpose (6.5 s between Wikipedia calls; 429s happen). | no | 26-entry verified seed (`ciphers_seed.json`); `fetch` falls back to it when offline |
| prizes | works: the Erdős problems database (teorth/erdosproblems `problems.yaml` on raw.githubusercontent.com) + formal-conjectures Lean files for statements and years. erdosproblems.com itself is not scraped (its robots.txt blocks AI agents). | no | 19-entry verified seed (`prizes_seed.json`: Clay problems, Collatz prize, EFF prime awards, XPRIZE Healthspan and Quantum Applications, Discovered Materials, Hutter Prize, ARC-AGI-3, Vesuvius Challenge); `import` YAML/JSON/JSONL/CSV/Parquet |
| math | works: the open Erdős problems that carry no prize (same database and Lean files as prizes; those with money stay under prizes). Ones a finite computation would settle come first, then the least discussed. Famous conjectures are left out. After those, the open questions of the Kourovka Notebook (group theory, since 1965) from its arXiv page. | no | 20-entry verified seed (`math_seed.json`) |
| physics | works: old laboratory reports first (OSTI.gov, 1940 to 1975, only where the abstract itself says something went unexplained), then Wikipedia categories (unsolved problems in physics, ghost lights, unidentified sounds, anomalous weather). Pages about people, places, instruments and solved cases are dropped. | no | 13-entry verified seed (`physics_seed.json`); `fetch` falls back to it when offline |
| medical | works: a picked list of major diseases without a reliable cure (cancers, brain, infections, immune system, ME/CFS), plus Wikipedia categories (illnesses and syndromes of unknown cause, unsolved problems in biology and neuroscience, abandoned drugs). Desk research only, not medical advice: anything that would need testing on people is scored as out of reach. | no | 13-entry verified seed (`medicine_seed.json`); `fetch` falls back to it when offline |
| languages | works: Wikipedia (undeciphered scripts and the inscriptions written in them, extinct languages nobody can place). Languages still spoken are dropped. The supply is small: about 200. Slow on purpose. | no | 8-entry verified seed (`languages_seed.json`) |
| astronomy | works: old reports about the sky (OSTI.gov, as for physics), Wikipedia's unsolved problems in astronomy, then Harvard's scanned plates. DASCH publishes no candidate list, so the plate part emits the verified seed and enriches each entry live from the keyless DASCH DR7 API (APASS match + lightcurve summary). After 15 entries it has nothing new. | no (optional `DASCHLAB_API_KEY` for higher rate limits) | 4-entry verified seed (`astronomy_seed.json`) + 15 plate entries (Tang 2012 thesis tables + arXiv:1601.03256); `import` CSV/VizieR TSV/JSON/JSONL/Parquet for lists you download |

## Known limits

- Ranking multiplies by `achievable`, but cards scored before that field existed use
  `solvable_now` instead, which scores "the blocker is gone" rather than "one person can win";
  run `archived score --top N` to give the rows that matter a real `achievable`.
- The `api` backend, `verify` (both backends) and Ollama have only been tested
  with mocks; `cli` scoring has been run live.
- `import_file` loads a whole file into memory; split multi-GB bulk files first.
- Approximate dates ("18th century", "1400s", "c. 3100 BCE") are stored as their first
  year with `extra.year_approx`; the board shows `~1700` (hover: the source's wording),
  briefs and `top` show `c. 1700`. Year filters still match that single year, not the
  whole century.
