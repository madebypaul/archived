"""Shared data contracts. Every module builds on these; change them only on purpose.

Rule: identifiers (source_id, link) come ONLY from real source records.
No LLM output is ever written into source_id or link.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SOURCES = ("math", "physics", "astronomy", "medicine", "ciphers", "languages", "prizes", "patents")
# Left out when a run covers "all" sources (ask for it by name): the patent backlog is ~27,000 long and
# few old patents can still earn anything, so a default run never spends calls on it.
BY_NAME_ONLY: tuple[str, ...] = ("patents",)
SOURCE_LABELS = {
    "math": "MATH",
    "patents": "PATENT",
    "ciphers": "CIPHER",
    "languages": "LANGUAGE",
    "prizes": "PRIZE",
    "physics": "PHYSICS",
    "astronomy": "ASTRONOMY",
    "medicine": "MEDICAL",  # the stored key stays "medicine", so records already loaded keep working
}

# 0-100 sub-scores stored on every scorecard.
SCORE_FIELDS = (
    "solvable_now",  # did it die for lack of something we now have?
    "proof",  # can a win be verified (bench test, readable plaintext, measured result)?
    "payout",  # prize, bounty or market value
    "market",  # can ONE person build and sell a product, kit or service from it, and get there first?
    "ownable",  # patentable improvement, or a discovery you can name
    "recognition",  # would a win get public credit?
    "impact",  # tangible benefit (energy, water, cooling, food, waste, knowledge)
    "crowded",  # how many others are already on it (HIGH = crowded = bad)
    "achievable",  # chance ONE person with modern tools and a modest budget gets a verifiable win
)

# Sub-scores that may be NULL: cards scored before the field existed. The ranker leaves an
# unknown value out of the weighted mean for that row (its weight leaves both sums); it is
# never read as 0 or 50.
# achievable is NOT inside the weighted mean: it scales the result (see ranking.py). A NULL
# achievable (cards made before it existed) falls back to solvable_now there.
NULLABLE_SCORE_FIELDS = ("market", "achievable")

# Derived 0-100 fields the ranker also uses (computed, never stored by the LLM):
#   uncrowded = 100 - crowded
#   cheapness = from cost_usd: 0 -> 100, $1,000 -> ~50, $10,000+ -> ~0 (log scale)
RANK_FIELDS = (
    "solvable_now",
    "proof",
    "payout",
    "market",
    "ownable",
    "recognition",
    "impact",
    "uncrowded",
    "cheapness",
)

# "rank by" options. Weights = BASE + sum of BOOSTS of every selected option.
# value = sum(w[f] * v[f]) / sum(w[f]) over RANK_FIELDS (a NULL market is left out of both sums);
# score = round(value * f(achievable) * f(each picked option)), f(x) = 0.05 + 0.95 * x / 100; see ranking.py.
BASE_WEIGHTS = {f: 1.0 for f in RANK_FIELDS}
RANK_BOOSTS: dict[str, dict[str, float]] = {
    "overall": {},
    # +3 each, so one picked option clearly reorders the board against the achievability factor
    "money": {"payout": 3.0, "market": 3.0},  # prizes AND build-and-sell
    "patent": {"ownable": 3.0},  # boost counts only for rows whose payoff is "patent?"; obvious_combination halves ownable
    "recognition": {"recognition": 3.0, "proof": 1.5},
    "cheapest": {"cheapness": 3.0},
    "impact": {"impact": 3.0},
}
RANK_OPTIONS = tuple(RANK_BOOSTS)
# Options whose boost counts only for some rows: option -> the payoff tag a row must carry
# (its payoff equals the tag, or its payoff list contains it). For every other row the option adds
# no weight at all, so the weights differ per row.
CONDITIONAL_BOOSTS: dict[str, str] = {"patent": "patent?"}

DIFFICULTY = ("easy", "medium", "hard", "extreme")
# easy    = a weekend, known methods
# medium  = 1-4 weeks, some new skills
# hard    = months, expert knowledge or equipment
# extreme = experts have tried and failed; a long shot

PAYOFF = ("patent?", "prize", "name it", "build", "sell")
# patent? = a patentable improvement might exist; prize = a documented cash prize or bounty;
# name it = a discovery you can name and publish; build = something useful to build and use;
# sell = make it and sell it (a product, kit or service one person can sell).

WHY_DIED = (
    "MISSING_ENABLER",  # sensing, control, simulation, materials, fabrication, compute
    "INPUT_PRICE_CHANGED",  # e.g. cheap PV, cheap off-peak power
    "MARKET_OR_REGULATION",
    "PHYSICS_LIMITED",
    "UNKNOWN",
)

STATUSES = ("new", "skipped", "working", "solved", "dead")
HIDDEN_STATUSES = ("skipped", "dead")  # sink off the board, stay in the database
# The star is a flag beside the status (my_status.starred), so a project can be working AND starred.
# "starred" was a status before schema 3. It is still accepted wherever a status is set
# (db.set_status, POST /api/status, `archived status ID starred`) as an alias: it stars the
# project and leaves its status unchanged.
STAR_STATUS_ALIAS = "starred"

# A row with one of these statuses is never the board's NEXT pick (the ranker still lists it).
NOT_NEXT_STATUSES = ("solved", "skipped", "dead")

STAGES = ("code", "ollama", "llm", "verified")


@dataclass
class RawRecord:
    """One candidate pulled from a real source. Never invented."""

    source: str  # one of SOURCES
    source_id: str  # stable id from the source itself, e.g. "US-1781541-A"
    title: str
    year: int | None  # patent: grant year; cipher: year written; plate: year taken; prize: year first posed.
    # BCE years are negative ints (-1800 = 1800 BCE); None = the source states no year.
    link: str  # URL of the real source record, built only from stored ids
    excerpt: str = ""  # the text the scorer reads (OCR excerpt, description...)
    category: str | None = None  # source-specific category, e.g. "cooling"
    extra: dict[str, Any] = field(default_factory=dict)  # JSON-serializable raw fields


@dataclass
class ScoreCard:
    """One scoring pass for one project. Old cards are kept; the newest wins."""

    project_id: int
    solvable_now: int
    proof: int
    payout: int
    ownable: int
    recognition: int
    impact: int
    crowded: int
    cost_usd: int | None  # cheapest first test + build estimate, USD
    difficulty: str  # one of DIFFICULTY
    payoff: str  # one of PAYOFF
    why_it_died: str  # one of WHY_DIED
    what_changed: str  # concrete modern enabler, one line
    why_line: str  # the one-line WHY shown on the board
    first_test: str  # cheapest simulation / bench check
    physics_risk: str  # one line
    obvious_combination: bool = False  # "old device + sensors/AI" with no specific mechanism
    market: int | None = None  # 0-100 build-and-sell score; None = unknown (cards made before it existed)
    achievable: int | None = None  # 0-100 chance one person gets a verifiable win; None = unknown (old cards)
    summary: str = ""  # 2-3 plain-English sentences: what it is, why it may be doable now ("" = none)
    evidence: dict[str, Any] = field(default_factory=dict)  # per-field reasons + code signals + verify sources
    model: str = ""  # the model id, or "code"
    prompt_version: str = ""
    stage: str = "llm"  # one of STAGES
