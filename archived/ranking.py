"""Ranking: weights, cheapness, filters and tie-breaks (mirrored in JS from /api/weights).

value   = sum(w[f] * v[f]) / sum(w[f]) over models.RANK_FIELDS (achievable is NOT in the mean)
a       = achievable, or solvable_now when achievable is NULL (cards made before it existed)
score   = round_half_up(value * f(a) * f(option value) per picked option), f(x) = 0.05 + 0.95 * x / 100
          (a and option values clamped to 0..100)
weights = BASE_WEIGHTS + sum(RANK_BOOSTS[opt] for opt in options)   (empty = overall)
          an option in models.CONDITIONAL_BOOSTS ("patent") adds its boost only to rows whose
          payoff is (or lists) the tag "patent?"; other rows get no boost from it.

Unknown market (NULL on cards scored before market existed): market is left out of that
row's weighted mean, its weight removed from both sums. It is never read as 0 or 50.

Derived values:
  uncrowded = 100 - crowded
  cheapness = 100 at $0..$100, 50 at $1,000, 0 at $10,000+
              (clamp(200 - 50 * log10(cost)), i.e. -50 per decade); unknown cost -> 50
  patent selected and obvious_combination -> ownable halved before scoring (market is not)

Rounding is half-up (floor(x + 0.5)) so it matches JavaScript's Math.round exactly;
Python's built-in round() would round 72.5 to 72.

Ties: higher score, then higher achievable_used, then higher proof, then lower cost_usd (unknown last), then
title A-Z (case-insensitive), then id.

Filters (a dict; every key optional):
  sources        iterable of source names (empty/None = all)
  years          (from, to) inclusive, either end None; or "1800-1950" / "1800-" / "-1950" / "1900".
                 BCE years are negative ints (models.RawRecord.year); as text write
                 "500BCE-1950", "-500..1950" or "1800BC-1450BC". "-1950" alone means "up to 1950".
                 Unknown year is excluded only when a range is set.
  difficulty     iterable of difficulty levels (empty = all)
  budget_min     USD, inclusive: a non-negative number (or numeric text such as "1,000"), or None
  budget_max     USD, inclusive, same form. Both None = no budget filter (unknown cost kept).
                 If either is set, unknown cost is excluded and so is any cost outside the
                 range; min > max is swapped. Negative or non-numeric values raise ValueError.
                 (The old "budget" key ("<1k"/"any") is gone: a value other than "any" raises.)
  category       applied only when exactly one source is selected
  search         text; every whitespace-separated term must appear (case-insensitive)
                 in title, why_line, summary, excerpt or source_id
  include_hidden bool; skipped/dead rows are excluded unless True
  starred_only   bool (None = False); True keeps only rows whose `starred` is exactly True. Hidden
                 statuses still follow include_hidden. Any other value raises ValueError.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from archived.models import (
    BASE_WEIGHTS,
    BY_NAME_ONLY,
    CONDITIONAL_BOOSTS,
    DIFFICULTY,
    HIDDEN_STATUSES,
    RANK_BOOSTS,
    RANK_FIELDS,
    RANK_OPTIONS,
    SOURCE_LABELS,
    SOURCES,
)

ACHIEVABLE_FLOOR = 0.05  # f(x) = FLOOR + SLOPE * x / 100: achievability and each picked option
ACHIEVABLE_SLOPE = 0.95
SCORE_EXPLAIN = "score = value × achievability × each rank-by you pick: a project you can't win, or that can't pay off the way you picked, scores low"
UNKNOWN_COST_CHEAPNESS = 50.0
CHEAPNESS_AT_1USD = 200.0  # cheapness = clamp(CHEAPNESS_AT_1USD - CHEAPNESS_PER_DECADE * log10(cost), 0, 100)
CHEAPNESS_PER_DECADE = 50.0

# Friendly spellings accepted by the CLI and API ("best overall", "sky plates", "PATENT"...).
_OPTION_ALIASES = {"best": "overall", "best overall": "overall", "best-overall": "overall",
                   "all": "overall", "cheap": "cheapest", "patents": "patent"}
_SOURCE_ALIASES = {label.lower(): name for name, label in SOURCE_LABELS.items()}
_SOURCE_ALIASES.update({"sky plates": "astronomy", "sky-plates": "astronomy", "skyplates": "astronomy",
                        "skyplate": "astronomy", "sky plate": "astronomy", "plates": "astronomy", "space": "astronomy",
                        "lost languages": "languages", "lost language": "languages", "scripts": "languages",
                        "patent": "patents", "cipher": "ciphers", "prize": "prizes", "maths": "math",
                        "mathematics": "math"})
# A budget bound as text: optional "$", thousands commas, then a plain decimal number.
_BUDGET_NUMBER = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")  # ASCII digits, as in JS


def round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def cheapness(cost_usd: float | int | None) -> float:
    """0-100: cheaper is higher. $0..$100 -> 100, $1,000 -> 50, $10,000+ -> 0, unknown -> 50."""
    if cost_usd is None:
        return UNKNOWN_COST_CHEAPNESS
    try:
        cost = float(cost_usd)
    except (TypeError, ValueError):
        return UNKNOWN_COST_CHEAPNESS
    except OverflowError:  # an int too big for a float: JSON gives the browser +-Infinity
        cost = math.inf if cost_usd > 0 else -math.inf
    if math.isnan(cost):
        return UNKNOWN_COST_CHEAPNESS
    if cost <= 0:
        return 100.0
    return max(0.0, min(100.0, CHEAPNESS_AT_1USD - CHEAPNESS_PER_DECADE * math.log10(cost)))


# ----------------------------------------------------------------------------- options


def _split(value: Any) -> list[str]:
    """Accept "a,b", ["a", "b"], {"a"} or None; return trimmed, lower-cased, non-empty items."""
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, Iterable):
        items = []
        for v in value:
            items.extend(str(v).split(","))
    else:
        items = [str(value)]
    return [i.strip().lower() for i in items if i and i.strip()]


def normalize_options(options: Any) -> list[str]:
    """Validate rank-by options. Unknown names raise ValueError. Order kept, duplicates dropped."""
    out: list[str] = []
    for item in _split(options):
        name = _OPTION_ALIASES.get(item, item)
        if name not in RANK_OPTIONS:
            raise ValueError(f"unknown rank option {item!r}; choose from {', '.join(RANK_OPTIONS)}")
        if name not in out:
            out.append(name)
    return out


def has_payoff(row: Mapping[str, Any], tag: str) -> bool:
    """True when the row's payoff is `tag`, or its payoff list contains it."""
    payoff = row.get("payoff")
    if isinstance(payoff, (list, tuple)):
        return tag in payoff
    return payoff == tag


def weights(options: Any = None, row: Mapping[str, Any] | None = None) -> dict[str, float]:
    """BASE_WEIGHTS + the boosts of every selected option (empty selection = overall).

    An option in models.CONDITIONAL_BOOSTS counts only for a row carrying its payoff tag; with
    row=None the boost counts (the option's plain weights)."""
    w = dict(BASE_WEIGHTS)
    for opt in normalize_options(options):
        tag = CONDITIONAL_BOOSTS.get(opt)
        if tag is not None and row is not None and not has_payoff(row, tag):
            continue
        for field, boost in RANK_BOOSTS[opt].items():
            w[field] = w.get(field, 0.0) + boost
    return w


def _known(row: Mapping[str, Any], key: str) -> float | None:
    v = row.get(key)
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def achievable_used(row: Mapping[str, Any]) -> float:
    """The achievability factor input a (0..100): `achievable`, or `solvable_now` when achievable is
    missing / NULL / not a finite number (old cards), or 0 when neither is known. Clamped to 0..100."""
    a = _known(row, "achievable")
    if a is None:
        a = _known(row, "solvable_now")
    if a is None:
        a = 0.0
    return max(0.0, min(100.0, a))


def rank_values(row: Mapping[str, Any], options: Any = None) -> dict[str, float | None]:
    """The 0-100 value of every RANK_FIELD for one board row.

    market (models.NULLABLE_SCORE_FIELDS) that is missing, None or not a finite number is None
    (unknown) and score_row leaves it out. Other values that are missing or not a finite number
    count as 0. Text is read the way float() reads it (the browser mirror does the same)."""
    opts = normalize_options(options)

    def known(key: str) -> float | None:
        v = row.get(key)
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError):
            return None
        return f if math.isfinite(f) else None

    def num(key: str) -> float:
        f = known(key)
        return 0.0 if f is None else f

    values: dict[str, float | None] = {
        "solvable_now": num("solvable_now"),
        "proof": num("proof"),
        "payout": num("payout"),
        "market": known("market"),
        "ownable": num("ownable"),
        "recognition": num("recognition"),
        "impact": num("impact"),
        "uncrowded": 100.0 - num("crowded"),
        "cheapness": cheapness(row.get("cost_usd")),
    }
    if "patent" in opts and row.get("obvious_combination"):
        values["ownable"] = values["ownable"] / 2.0  # ownable only: market is never halved
    return {f: values[f] for f in RANK_FIELDS}


def value_row(row: Mapping[str, Any], options: Any = None) -> float:
    """The weighted mean over RANK_FIELDS, in that order (no achievability factor). A field whose
    value is None (unknown market) leaves the mean: its weight is removed from both sums."""
    w = weights(options, row)
    v = rank_values(row, options)
    present = [f for f in RANK_FIELDS if v[f] is not None]
    total_w = sum(w[f] for f in present)
    if total_w <= 0:
        return 0.0
    return sum(w[f] * v[f] for f in present) / total_w


def option_value(row: Mapping[str, Any], opt: str, options: Any = None) -> float:
    """How well a row delivers one picked option (0-100): the boost-weighted mean of that option's
    fields (a None field leaves it). A conditional option ("patent") is 0 for a row without its
    payoff tag; an option with no known field is 0. Clamped to 0-100 like achievable_used."""
    tag = CONDITIONAL_BOOSTS.get(opt)
    if tag is not None and not has_payoff(row, tag):
        return 0.0
    v = rank_values(row, options)
    boosts = RANK_BOOSTS[opt]
    present = [f for f in boosts if v.get(f) is not None]
    total_w = sum(boosts[f] for f in present)
    if total_w <= 0:
        return 0.0
    return max(0.0, min(100.0, sum(boosts[f] * v[f] for f in present) / total_w))


def score_row(row: Mapping[str, Any], options: Any = None) -> int:
    """round_half_up(value * f(a) * f(option_value) for each picked option), f(x) = 0.05 + 0.95 * x / 100.

    a = achievable_used(row). The factors multiply in this order (achievability, then options in
    normalize_options order) so the JS mirror rounds identically."""
    s = value_row(row, options)
    s *= ACHIEVABLE_FLOOR + ACHIEVABLE_SLOPE * achievable_used(row) / 100
    for opt in normalize_options(options):
        s *= ACHIEVABLE_FLOOR + ACHIEVABLE_SLOPE * option_value(row, opt, options) / 100
    return round_half_up(s)


# ----------------------------------------------------------------------------- filters

SEARCH_FIELDS = ("title", "why_line", "summary", "excerpt", "source_id")


def normalize_source(name: str) -> str:
    key = str(name).strip().lower()
    key = _SOURCE_ALIASES.get(key, key)
    if key not in SOURCES:
        raise ValueError(f"unknown source {name!r}; choose from {', '.join(SOURCES)}")
    return key


def normalize_sources(value: Any) -> list[str]:
    out: list[str] = []
    for item in _split(value):
        if item == "all":
            return []
        name = normalize_source(item)
        if name not in out:
            out.append(name)
    return out


def normalize_difficulty(value: Any) -> list[str]:
    out: list[str] = []
    for item in _split(value):
        if item == "any":
            return []
        if item not in DIFFICULTY:
            raise ValueError(f"unknown difficulty {item!r}; choose from {', '.join(DIFFICULTY)}")
        if item not in out:
            out.append(item)
    return out


def parse_budget_bound(value: Any, name: str = "budget") -> int | float | None:
    """One budget bound in USD: None / "" -> None (no bound); a non-negative finite number,
    or text like "500", "$1,000", "2500.50" -> that number (an int when it is whole).
    Negative, non-numeric, non-finite and true/false values raise ValueError."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number of US dollars, got {value!r}")
    if isinstance(value, (int, float)):
        try:
            v = float(value)
        except OverflowError:
            raise ValueError(f"{name} must be a finite number of US dollars, got {value!r}") from None
    elif isinstance(value, str):
        text = value.strip()
        if text == "":
            return None
        if text.startswith("$"):
            text = text[1:].strip()
        text = text.replace(",", "")
        if not _BUDGET_NUMBER.fullmatch(text):
            raise ValueError(f"{name} must be a number of US dollars (e.g. 500 or 1,000), got {value!r}")
        v = float(text)
    else:
        raise ValueError(f"{name} must be a number of US dollars, got {value!r}")
    if not math.isfinite(v):
        raise ValueError(f"{name} must be a finite number of US dollars, got {value!r}")
    if v < 0:
        raise ValueError(f"{name} must be 0 or more (US dollars), got {value!r}")
    return int(v) if v.is_integer() else v


def normalize_budget(budget_min: Any = None, budget_max: Any = None) -> tuple[int | float | None, int | float | None]:
    """(budget_min, budget_max), each a non-negative number or None; min > max is swapped."""
    lo = parse_budget_bound(budget_min, "budget_min")
    hi = parse_budget_bound(budget_max, "budget_max")
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    return lo, hi


def within_budget(cost: Any, budget_min: Any = None, budget_max: Any = None) -> bool:
    """The budget filter for one cost (bounds already normalized, inclusive). No bound keeps
    everything, unknown cost included; any bound excludes unknown cost."""
    if budget_min is None and budget_max is None:
        return True
    if cost is None:
        return False
    if budget_min is not None and cost < budget_min:
        return False
    if budget_max is not None and cost > budget_max:
        return False
    return True


def refuse_old_budget(value: Any) -> None:
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "any")):
        return
    raise ValueError(f"the budget filter {value!r} was replaced by budget_min / budget_max (US dollars, "
                     "inclusive; unknown cost is left out when either is set), e.g. budget_max=1000")


_YEAR_TOKEN = r"(?:(-?\d+)\s*(BCE|BC|CE|AD)?)"
_YEAR_RANGE = re.compile(rf"^\s*{_YEAR_TOKEN}?\s*(?:(\.\.|\bto\b|-)\s*{_YEAR_TOKEN}?)?\s*$", re.IGNORECASE)


def _year_value(num: str | None, era: str | None) -> int | None:
    if num is None:
        return None
    n = int(num)
    if era and era.upper() in ("BCE", "BC"):
        return -abs(n)
    return n


def parse_years(value: Any) -> tuple[int | None, int | None]:
    """"1800-1950" -> (1800, 1950); "1800-" -> (1800, None); "-1950" -> (None, 1950);
    "1900" -> (1900, 1900); "500BCE-1950" / "-500..1950" -> (-500, 1950) (BCE years are negative);
    (a, b) / [a, b] / {"from": a, "to": b} pass through."""
    if value is None or value == "":
        return (None, None)
    if isinstance(value, Mapping):
        lo, hi = value.get("from"), value.get("to")
    elif isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise ValueError(f"years must be (from, to), got {value!r}")
        lo, hi = value
    else:
        text = str(value).strip().replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
        if re.fullmatch(r"-\s*\d+", text):  # "-1950": everything up to 1950 (CLI convention)
            return (None, int(text.replace("-", "").strip()))
        m = _YEAR_RANGE.match(text)
        if not m or not (m.group(1) or m.group(4)):
            raise ValueError(f"bad years {value!r}; use e.g. 1800-1950, 1900-, -1950 or 500BCE-1950")
        lo_i = _year_value(m.group(1), m.group(2))
        hi_i = _year_value(m.group(4), m.group(5)) if m.group(3) else lo_i
        if lo_i is not None and hi_i is not None and lo_i > hi_i:
            lo_i, hi_i = hi_i, lo_i
        return (lo_i, hi_i)

    def to_int(v: Any) -> int | None:
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return None
        try:
            return int(str(v).strip())
        except ValueError as exc:
            raise ValueError(f"bad year {v!r}; use e.g. 1800-1950") from exc
    lo_i, hi_i = to_int(lo), to_int(hi)
    if lo_i is not None and hi_i is not None and lo_i > hi_i:
        lo_i, hi_i = hi_i, lo_i
    return (lo_i, hi_i)


def format_year(year: Any, unknown: str = "?") -> str:
    """Display form of a stored year: 1930 -> "1930", -1800 -> "1800 BCE", None -> unknown."""
    if year is None or isinstance(year, bool):
        return unknown
    try:
        y = int(year)
    except (TypeError, ValueError):
        return unknown
    return f"{-y} BCE" if y < 0 else str(y)


def make_filters(
    sources: Any = None,
    years: Any = None,
    difficulty: Any = None,
    budget_min: Any = None,
    budget_max: Any = None,
    category: str | None = None,
    search: str | None = None,
    include_hidden: bool = False,
    starred_only: bool = False,
) -> dict[str, Any]:
    """Build a normalized filters dict (raises ValueError on bad values)."""
    return normalize_filters({
        "sources": sources, "years": years, "difficulty": difficulty, "budget_min": budget_min,
        "budget_max": budget_max, "category": category, "search": search, "include_hidden": include_hidden,
        "starred_only": starred_only,
    })


def normalize_starred_only(value: Any) -> bool:
    """The starred_only filter: True / False, None = False. Anything else (1, "yes", ...) raises."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f"starred_only must be true or false, got {value!r}")
    return value


def normalize_filters(filters: Mapping[str, Any] | None) -> dict[str, Any]:
    f = dict(filters or {})
    refuse_old_budget(f.get("budget"))
    category = f.get("category")
    category = str(category).strip() if category not in (None, "") else None
    search = f.get("search", f.get("q", f.get("text")))
    search = str(search).strip() if search not in (None, "") else None
    budget_min, budget_max = normalize_budget(f.get("budget_min"), f.get("budget_max"))
    return {
        "sources": normalize_sources(f.get("sources", f.get("source"))),
        "years": parse_years(f.get("years")),
        "difficulty": normalize_difficulty(f.get("difficulty")),
        "budget_min": budget_min,
        "budget_max": budget_max,
        "category": category,
        "search": search,
        "include_hidden": bool(f.get("include_hidden", False)),
        "starred_only": normalize_starred_only(f.get("starred_only")),
    }


def passes(row: Mapping[str, Any], filters: Mapping[str, Any] | None) -> bool:
    """True when the row survives every filter (filters may be raw or normalized)."""
    return _passes(row, normalize_filters(filters))


def _passes(row: Mapping[str, Any], f: Mapping[str, Any]) -> bool:
    if not f["include_hidden"] and row.get("status") in HIDDEN_STATUSES:
        return False
    if f["starred_only"] and row.get("starred") is not True:
        return False
    if f["sources"] and row.get("source") not in f["sources"]:
        return False
    lo, hi = f["years"]
    if lo is not None or hi is not None:
        year = row.get("year")
        if year is None:
            return False
        if lo is not None and year < lo:
            return False
        if hi is not None and year > hi:
            return False
    if f["difficulty"] and row.get("difficulty") not in f["difficulty"]:
        return False
    if not within_budget(row.get("cost_usd"), f["budget_min"], f["budget_max"]):
        return False
    if f["category"] and len(f["sources"]) == 1:
        if (row.get("category") or "").lower() != f["category"].lower():
            return False
    if f["search"]:
        hay = " ".join(str(row.get(k) or "") for k in SEARCH_FIELDS).casefold()
        if not all(term in hay for term in f["search"].casefold().split()):
            return False
    return True


# ----------------------------------------------------------------------------- rank


def _sort_key(row: Mapping[str, Any]) -> tuple:
    cost = row.get("cost_usd")
    title = str(row.get("title") or "")
    return (
        -row["score"],
        -row["achievable_used"],
        -(row.get("proof") or 0),
        cost is None,
        cost if cost is not None else 0,
        title.casefold(),
        title,
        row.get("id") or 0,
    )


def rank(rows: Iterable[Mapping[str, Any]], options: Any = None, filters: Mapping[str, Any] | None = None) -> list[dict]:
    """Filter, score and order board rows. Returns new dicts with `score` and `rank` (1-based)."""
    opts = normalize_options(options)
    f = normalize_filters(filters)
    out = []
    for row in rows:
        if not _passes(row, f):
            continue
        r = dict(row)
        r["score"] = score_row(r, opts)
        a = achievable_used(r)
        r["achievable_used"] = int(a) if a.is_integer() else a
        out.append(r)
    out.sort(key=_sort_key)
    for i, r in enumerate(out, start=1):
        r["rank"] = i
    return out


def weights_payload(categories: Mapping[str, Iterable[str]] | None = None) -> dict[str, Any]:
    """The /api/weights body: everything the browser needs to mirror this ranking.

    `categories` maps source -> categories; when omitted it is read from the source
    registry (sources that are not installed yet are skipped).
    """
    if categories is None:
        categories = {}
        try:
            from archived.sources import all_sources

            for src in all_sources():
                categories[src.name] = list(src.categories)
        except Exception:  # a broken source module must not break the board
            categories = {}
    return {
        "base": dict(BASE_WEIGHTS),
        "boosts": {k: dict(v) for k, v in RANK_BOOSTS.items()},
        "rank_fields": list(RANK_FIELDS),
        "options": list(RANK_OPTIONS),
        "difficulty": list(DIFFICULTY),
        "sources": list(SOURCES),
        "by_name_only": list(BY_NAME_ONLY),
        "source_labels": dict(SOURCE_LABELS),
        "categories": {k: list(v) for k, v in categories.items()},
        "cheapness": {"unknown": UNKNOWN_COST_CHEAPNESS, "at_1usd": CHEAPNESS_AT_1USD,
                      "per_decade": CHEAPNESS_PER_DECADE,
                      "formula": "clamp(200 - 50*log10(cost), 0, 100); cost<=0 -> 100"},
        "conditional_boosts": {k: {"payoff": v} for k, v in CONDITIONAL_BOOSTS.items()},
        "achievable": {"floor": ACHIEVABLE_FLOOR, "slope": ACHIEVABLE_SLOPE, "fallback": "solvable_now"},
        "explain": SCORE_EXPLAIN,
        "hidden_statuses": list(HIDDEN_STATUSES),
        "rounding": "half-up (Math.round)",
    }
