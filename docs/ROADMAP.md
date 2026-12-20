# archived: vision and roadmap

## The idea

Plenty of old problems were dropped because the tools of their time couldn't crack them.
Some are 140-year-old patents, some are ciphers nobody could read, some are prizes nobody
has claimed, and some are variable stars on century-old glass plates. Many are now within
reach of one person with modern software, cheap compute, 3D printing, public datasets and a
weekend.

archived is the index that finds those problems before anyone else does. It answers one
question: **which of these old problems can I actually win now, and what would winning pay?**

- **It finds** candidates from real public sources.
- **It scores** each one with a small, cheap model on a fixed scorecard: can it be won now,
  what it costs, what it pays, how much proof exists.
- **It ranks** them on a local leaderboard, with filters for what the user cares about today:
  money, a patent, recognition, cheapest or impact.
- **It tracks** what happened next: star, status (new / working / solved / dead / skipped) and notes.
- **It hands off.** A SOLVE brief (`archived brief ID`) is a self-contained markdown file that
  starts a separate working session whose only job is to solve that one problem.

archived itself never solves anything. Keeping the index and the solving apart keeps the
index cheap, fast and honest.

## Why it's private

The winning move is often: take an expired, public patent, improve it with modern tools,
then file a provisional patent on the improvement. The old patent is public; **the
improvement is the secret.** So every lead, score, note and brief stays in `findings/` on
the user's own machine. It is never pushed, synced or uploaded, until any provisional
patent is filed. The same goes for prize attempts: no one should learn which ones the user
is chasing.

## How a problem flows

```
source --> stage 0 dedupe --> stage 1 code filter --> stage 2 model scorecard --> board
                               (junk keeps a reason)    (--max-calls cap)         |
                                                                                  v
          solved / dead <-- separate solving session   <-- SOLVE brief <-- star + verify top 10
```

- **FIND MORE** in the UI (or `archived find-more`) pulls new records. A fair queue makes sure
  one source, category or era can't crowd out the rest. Within patents, the backlog is
  spread across categories and 5-year buckets.
- **Stage 1** is code only and free. Every junk row it drops is a paid call saved.
- **Stage 3** (`archived verify --top 10`) web-checks only the very top: is the prize still
  open, is the patent really expired, has someone already done it?

## Ranking philosophy

**Achievability comes first.** A problem worth $1M that nobody can solve is worth nothing to
the user. So the score is the value of the scorecard *multiplied* by achievability, and by
how well the row delivers each rank-by option the user picked (the formula is in
[RULES.md](RULES.md) and the README). This is why the famous unsolved problems (P vs NP,
the other Clay problems) sit low, and why a cheap, buildable patent can outrank a big prize.

The weights are a first guess, not gospel. In the user's words: "don't assume I'm
correct". Tune them from real results: when a top-ranked project turns out to be a dud, or a
low one turns out great, that is the signal to adjust. Every tune goes through
`ranking.py`, then the JS mirror, then `tools/regen_rank_cases.py` and the tests.

## Sources today

| source | where it comes from | what a win looks like |
|---|---|---|
| patents | Zenodo "U.S. Historic Patent Claims 1836-1975" (1870-1899 file imported); BigQuery code is written but not yet run | build it, sell it, or improve it and file a provisional patent |
| ciphers | Wikipedia lists + the DECODE database | first to read it: recognition, sometimes a prize |
| prizes | the Erdős problems database + a hand-verified seed: Clay, Collatz, EFF primes, XPRIZE, Discovered Materials, Hutter, ARC-AGI-3, Vesuvius Challenge | prize money and recognition |
| math | the open Erdős problems without prize money (those with money are under prizes), then the Kourovka Notebook: about 1,000 open questions in group theory, collected since 1965 | a proof or a counterexample a checker accepts |
| physics | old laboratory reports that say themselves something went unexplained (OSTI.gov, 1940-1975), and Wikipedia's categories of open problems and unexplained lights, sounds and weather | a repeatable measurement, a published result |
| medical | a picked list of major diseases (cancers, brain, infections, immune system), and Wikipedia's categories of illnesses of unknown cause, old outbreaks and abandoned drugs | a documented answer from records or open data (desk research only) |
| astronomy | old reports about the sky (OSTI.gov), Wikipedia's open problems, Harvard's scanned plates (DASCH, Tang 2012) | an explanation that fits the data, or a confirmed variable star |
| lost languages | Wikipedia's undeciphered scripts, their inscriptions, and extinct languages nobody can place | first to read it, or to place it |

## Where it stands (December 2026)

- v1 is built and on `main` (PRs #1 to #3): the leaderboard UI, the filter, the project
  page, the star, the scoring pipeline, 4 sources, prizes beyond math, and the logo. Since then:
  physics and medical, the history view, backup and export, then math, astronomy (which took in
  the sky plates), lost languages, the first old-report archive, the `only the hunt` filter,
  the `laptop only` switch, and the Kourovka Notebook as a second math list.
- The patents file holds about 480k patents. The code filter keeps about 15k, and only a few
  dozen have been scored so far.
- **Scores are low across the board** (the best are in the 20s out of 100). That is honest:
  the scored sample is tiny and most old patents are crafts with no modern edge. Better
  candidates need more of the backlog scored, and more sources.
- The user's PC builds its own database from public sources, in one
  file. `archived backup` copies it.

## Next, in order

1. **The road to 1,000 per topic, then the big cut.** Every topic should list about 1,000
   projects; after that, everything that does not feel like a hunt is set to `skipped` (nothing is
   deleted, and what the user starred or marked stays). Until then the board already lists only what
   passes the hunt, and the rest is in the history. Extreme ones are not cut for being hard. Medical, patents and math are past 1,000 and
   ciphers are close. The way there for the rest is forgotten papers, not more encyclopedia pages:
   Europe PMC for medicine (old abstracts with citation counts), more paper archives for physics
   and astronomy. Lost languages (about 200) and prizes may
   not have 1,000 in existence, so they count as full when their sources run dry. Read a sample
   of each new archive before scoring it: of the first hundred old laboratory reports scored, none
   passed the hunt. Most are routine measurements, however forgotten.
   **Patents wait.** About sixty were scored and none reached 50 on money, so they are fetched and
   scored only when named.
2. **Clean OCR junk out of old patent titles** (run-together and misread words from the
   scans). This is code only and free.
3. **Import more patent years.** The Zenodo deposit has ten files covering 1836-1975. Import
   them one file at a time with `--max-calls 0` (free), then score with the fair queue. The
   1870-1899 file needed about 1.2 GB of RAM.
4. **More prize sources, beyond math.** Ideas to research: XPRIZE's other open prizes,
   Challenge.gov (US government prize competitions), NASA challenges, HeroX, and Kaggle
   competitions (often very achievable). Each must be checked against its live page before
   it becomes a seed entry, with quotes matched exactly. Never add one from memory.
5. **More astronomy leads.** DASCH publishes no candidate list for its plates, so import
   published candidate tables (VizieR TSV or CSV) as they are found.
6. **Verify the top 10** once the board has real contenders (`archived verify --top 10`,
   capped).
7. **First real solve.** Star the best contender, export its brief, solve it in a fresh
   session, then record the outcome (status and notes). Improve the brief format
   from what that session needed and didn't have.
8. **Make the PC setup reproducible.** Commit the launcher (`archived-app.vbs`, with no
   personal paths) and a short Windows install note, so a reinstall doesn't depend on
   memory.

## Later / open questions

- **archived.dev.** The user owns the domain and may turn the index into a public site: a
  historical index of unsolved things. It would be built from `archived export` (the public
  record only). Scores, notes, stars and leads stay in `findings/`. Every source gets its
  credit and licence (Wikipedia text is CC BY-SA 4.0).
- **A patent path checklist.** From a working improvement to a filed provisional: what to
  write down, and what must stay private until the filing.
- **Fresh sources** beyond these eight: lost-technology lists, open problem lists in
  chemistry and computer science, and citizen-science backlogs. Add one only if it has a real,
  checkable source and a clear way to win.
- **Re-weighting from outcomes.** Once a few projects are solved or dead, compare what the
  scorecard predicted with what happened.

## Decisions so far (and why)

- **Index only, never solve.** This keeps it cheap and keeps each solve in a focused session.
- **One small model for all scoring and verify; small `--max-calls` caps; re-score only the top 10.**
  Credits are real money.
- **Achievability multiplies the score,** and each picked rank-by option multiplies too
  (floor 0.05). Before this, P vs NP ranked #1.
- **The star is separate from status,** so a project can be working *and* starred.
- **The UI follows real tools, not design trends.** The filter borrows from arXiv, FluxBB, fzf
  and htop. The look is dark monospace, 1px lines, no boxes around rows, and no light mode.
  The copy link reads "copy text".
- **The logo:** a 1px frame with a block cursor on a 16x16 pixel grid, echoing the
  `archived_` wordmark.
