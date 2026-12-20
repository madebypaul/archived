"""ranking.py: weights, cheapness, patent halving, ties, filters."""

from __future__ import annotations

import copy
import math

import pytest

from archived import ranking
from archived.models import BASE_WEIGHTS, RANK_FIELDS


def row(i: int = 1, **kw) -> dict:
    base = {"id": i, "source": "patents", "source_label": "PATENT", "source_id": f"TEST-{i}",
            "title": f"Row {i}", "year": 1930, "link": f"https://example.org/{i}",
            "excerpt": "", "category": "cooling",
            "solvable_now": 50, "proof": 50, "payout": 50, "ownable": 50, "recognition": 50,
            "impact": 50, "crowded": 50, "cost_usd": 1000, "difficulty": "easy", "payoff": "build",
            "why_it_died": "UNKNOWN", "what_changed": "", "why_line": "", "first_test": "",
            "physics_risk": "", "obvious_combination": False, "evidence": {}, "stage": "llm",
            "model": "m", "status": "new", "note": None}
    base.update(kw)
    return base


def mean(r: dict, options=None) -> int:
    """The weighted mean (the `value`), rounded half up: what score was before the achievability factor."""
    return ranking.round_half_up(ranking.value_row(r, options))


@pytest.mark.parametrize("cost,expected", [
    (0, 100), (-3, 100), (50, 100), (100, 100), (1000, 50), (10_000, 0), (1_000_000, 0), (None, 50),
])
def test_cheapness_anchors(cost, expected):
    assert ranking.cheapness(cost) == pytest.approx(expected)


def test_cheapness_is_log_and_monotonic():
    assert ranking.cheapness(300) == pytest.approx(200 - 50 * math.log10(300))
    values = [ranking.cheapness(c) for c in (0, 10, 150, 500, 1000, 3000, 9000, 20000)]
    assert values == sorted(values, reverse=True)


def test_weights():
    assert ranking.weights([]) == BASE_WEIGHTS
    assert ranking.weights(None) == BASE_WEIGHTS
    assert ranking.weights(["overall"]) == BASE_WEIGHTS
    w = ranking.weights(["money", "recognition"])
    assert w["payout"] == 4.0 and w["recognition"] == 4.0 and w["proof"] == 2.5 and w["impact"] == 1.0
    assert ranking.weights("money,cheapest")["cheapness"] == 4.0
    assert ranking.weights(["money", "money"])["payout"] == 4.0  # duplicates count once
    with pytest.raises(ValueError):
        ranking.weights(["fame"])


def test_score_formula_overall():
    r = row(solvable_now=80, proof=70, payout=40, ownable=50, recognition=30, impact=60,
            crowded=20, cost_usd=0)
    # (80+70+40+50+30+60+80+100)/8 = 63.75
    assert mean(r) == 64


def test_score_formula_with_boosts():
    r = row(solvable_now=80, proof=70, payout=40, ownable=50, recognition=30, impact=60,
            crowded=20, cost_usd=0)
    # money: payout weight 4 -> (510 + 3*40) / 11 = 57.27
    assert mean(r, ["money"]) == 57
    # recognition: recognition 4, proof 2.5 -> (510 + 3*30 + 1.5*70) / 12.5 = 56.4
    assert mean(r, ["recognition"]) == 56


def test_rounding_is_half_up():
    # all 50 except solvable_now 54 -> 404 / 8 = 50.5 -> 51 (Python's round() would give 50)
    r = row(solvable_now=54, cost_usd=1000)
    assert mean(r) == 51
    assert ranking.round_half_up(72.5) == 73 and ranking.round_half_up(72.49) == 72


def test_patent_halves_ownable_only_for_obvious_combination():
    obvious = row(ownable=80, obvious_combination=True, payoff="patent?")
    specific = row(ownable=80, obvious_combination=False, payoff="patent?")
    assert ranking.rank_values(obvious, ["patent"])["ownable"] == 40
    assert ranking.rank_values(obvious, ["money"])["ownable"] == 80
    assert ranking.rank_values(specific, ["patent"])["ownable"] == 80
    assert ranking.score_row(obvious, ["patent"]) < ranking.score_row(specific, ["patent"])


def test_rank_values_derived_fields():
    v = ranking.rank_values(row(crowded=30, cost_usd=None))
    assert v["uncrowded"] == 70 and v["cheapness"] == 50
    assert tuple(v) == RANK_FIELDS


def test_rank_adds_score_and_rank_and_does_not_mutate():
    rows = [row(1, impact=10), row(2, impact=90)]
    before = copy.deepcopy(rows)
    out = ranking.rank(rows)
    assert rows == before
    assert [r["id"] for r in out] == [2, 1]
    assert [r["rank"] for r in out] == [1, 2]
    assert all("score" in r for r in out)


def test_tie_breaks():
    rows = [
        row(1, title="b", proof=50, cost_usd=None, impact=50, achievable=50),
        row(2, title="a", proof=50, cost_usd=None, impact=50, achievable=50),
        row(3, title="z", proof=50, cost_usd=500, impact=50, achievable=50),
        row(4, title="y", proof=50, cost_usd=100, impact=50, achievable=50),
        row(5, title="x", proof=60, cost_usd=None, impact=40, achievable=50),
    ]
    # equalize scores: tweak so every row scores the same
    target = min(ranking.score_row(r) for r in rows)
    for r in rows:  # solvable_now only moves the mean here: achievable is fixed at 50
        r["solvable_now"] = next(v for v in range(101) if ranking.score_row({**r, "solvable_now": v}) == target)
    assert len({ranking.score_row(r) for r in rows}) == 1
    out = ranking.rank(rows)
    # same score and same achievable: higher proof first, then known cost ascending, unknown last, then title A-Z
    assert [r["id"] for r in out] == [5, 4, 3, 2, 1]


def test_tie_break_achievable_before_proof():
    # same score, different achievable: the more achievable row first, even with less proof
    def pair():
        for hi_impact in range(101):
            for lo_impact in range(101):
                hi = row(1, title="zz", proof=10, achievable=100, solvable_now=100, payout=0, ownable=0,
                         recognition=0, impact=hi_impact)
                lo = row(2, title="aa", proof=90, achievable=60, impact=lo_impact)
                if ranking.score_row(hi) == ranking.score_row(lo):
                    return hi, lo
        raise AssertionError("no tied pair")

    hi, lo = pair()
    out = ranking.rank([lo, hi])
    assert out[0]["score"] == out[1]["score"]
    assert [r["id"] for r in out] == [1, 2] and [r["achievable_used"] for r in out] == [100, 60]


def test_title_tie_is_case_insensitive():
    rows = [row(1, title="beta"), row(2, title="Alpha")]
    assert [r["title"] for r in ranking.rank(rows)] == ["Alpha", "beta"]


def test_filter_sources_and_category():
    rows = [row(1, source="patents", category="cooling"),
            row(2, source="patents", category="water"),
            row(3, source="ciphers", category="cooling")]
    ids = lambda f: sorted(r["id"] for r in ranking.rank(rows, [], f))  # noqa: E731
    assert ids({}) == [1, 2, 3]
    assert ids({"sources": ["patents"]}) == [1, 2]
    assert ids({"sources": ["patents"], "category": "cooling"}) == [1]
    # category ignored unless exactly one source is selected
    assert ids({"category": "cooling"}) == [1, 2, 3]
    assert ids({"sources": ["patents", "ciphers"], "category": "cooling"}) == [1, 2, 3]
    assert ids({"sources": "sky plates"}) == []
    with pytest.raises(ValueError):
        ranking.rank(rows, [], {"sources": ["stamps"]})


def test_filter_years():
    rows = [row(1, year=1850), row(2, year=1950), row(3, year=None), row(4, year=2001)]
    ids = lambda f: sorted(r["id"] for r in ranking.rank(rows, [], f))  # noqa: E731
    assert ids({}) == [1, 2, 3, 4]  # unknown year kept when no range
    assert ids({"years": (1800, 1950)}) == [1, 2]  # inclusive, unknown dropped
    assert ids({"years": "1900-"}) == [2, 4]
    assert ids({"years": "-1900"}) == [1]
    assert ids({"years": {"from": 1950, "to": 1950}}) == [2]


def test_parse_years():
    assert ranking.parse_years("1800-1950") == (1800, 1950)
    assert ranking.parse_years("1950-1800") == (1800, 1950)
    assert ranking.parse_years("1900") == (1900, 1900)
    assert ranking.parse_years("") == (None, None)
    assert ranking.parse_years(None) == (None, None)
    assert ranking.parse_years("1800–1900") == (1800, 1900)
    with pytest.raises(ValueError):
        ranking.parse_years("eighteen-hundred")


def test_filter_difficulty():
    rows = [row(1, difficulty="easy"), row(2, difficulty="hard"), row(3, difficulty="medium"),
            row(4, difficulty="extreme")]
    ids = lambda f: sorted(r["id"] for r in ranking.rank(rows, [], f))  # noqa: E731
    assert ids({"difficulty": ["easy", "medium"]}) == [1, 3]
    assert ids({"difficulty": "extreme"}) == [4]
    with pytest.raises(ValueError):
        ranking.rank(rows, [], {"difficulty": ["trivial"]})


def test_filter_budget_min_max():
    rows = [row(1, cost_usd=0), row(2, cost_usd=90), row(3, cost_usd=100), row(4, cost_usd=500),
            row(5, cost_usd=1000), row(6, cost_usd=1001), row(7, cost_usd=None)]
    ids = lambda f: sorted(r["id"] for r in ranking.rank(rows, [], f))  # noqa: E731
    assert ids({}) == [1, 2, 3, 4, 5, 6, 7]  # no bound: unknown cost kept
    assert ids({"budget_min": None, "budget_max": None}) == [1, 2, 3, 4, 5, 6, 7]
    assert ids({"budget_min": "", "budget_max": ""}) == [1, 2, 3, 4, 5, 6, 7]
    assert ids({"budget_max": 500}) == [1, 2, 3, 4]  # inclusive; unknown cost excluded
    assert ids({"budget_min": 100, "budget_max": 1000}) == [3, 4, 5]
    assert ids({"budget_min": 1000, "budget_max": 100}) == [3, 4, 5]  # swapped like years
    assert ids({"budget_min": 0}) == [1, 2, 3, 4, 5, 6]  # any bound drops unknown cost
    assert ids({"budget_max": 0}) == [1]
    assert ids({"budget_min": 1001}) == [6]
    assert ids({"budget_max": "$1,000"}) == [1, 2, 3, 4, 5]
    assert ids({"budget_max": 999.5}) == [1, 2, 3, 4]
    assert ids({"budget": "any"}) == [1, 2, 3, 4, 5, 6, 7]  # the old "no limit" spelling is harmless


@pytest.mark.parametrize("bad", [-1, -0.5, "-5", "abc", "1k", "5k", True, False, float("nan"), float("inf"),
                                 "nan", "1e400", [500], {"usd": 5}, "1,0x", "١٠٠", 10**400])
def test_budget_bounds_reject_bad_values(bad):
    for key in ("budget_min", "budget_max"):
        with pytest.raises(ValueError, match=key):
            ranking.normalize_filters({key: bad})


def test_old_budget_key_is_refused_with_the_new_names():
    for old in ("<1k", "1k", "5k"):
        with pytest.raises(ValueError, match="budget_min / budget_max"):
            ranking.rank([row(1)], [], {"budget": old})


def test_parse_budget_bound():
    assert ranking.parse_budget_bound(None) is None and ranking.parse_budget_bound("  ") is None
    assert ranking.parse_budget_bound("1,000") == 1000 and isinstance(ranking.parse_budget_bound("1,000"), int)
    assert ranking.parse_budget_bound(" $ 250 ") == 250
    assert ranking.parse_budget_bound("2500.50") == 2500.5
    assert ranking.parse_budget_bound(1000.0) == 1000 and isinstance(ranking.parse_budget_bound(1000.0), int)
    assert ranking.parse_budget_bound(0) == 0
    assert ranking.normalize_budget(900, 100) == (100, 900)
    assert ranking.within_budget(None, None, None) and not ranking.within_budget(None, 0, None)
    assert ranking.within_budget(1000, 100, 1000) and not ranking.within_budget(1001, None, 1000)


def test_filter_search_and_hidden():
    rows = [row(1, title="Fog-catching mesh"), row(2, why_line="prize still OPEN"),
            row(3, excerpt="radiative night sky panel"), row(4, title="mesh", status="skipped"),
            row(5, title="other", status="dead")]
    ids = lambda f: sorted(r["id"] for r in ranking.rank(rows, [], f))  # noqa: E731
    assert ids({"search": "MESH"}) == [1]
    assert ids({"search": "open prize"}) == [2]  # every term, any order
    assert ids({"search": "night panel"}) == [3]
    assert ids({}) == [1, 2, 3]
    assert ids({"include_hidden": True}) == [1, 2, 3, 4, 5]
    assert ids({"search": "mesh", "include_hidden": True}) == [1, 4]


def test_filter_starred_only():
    rows = [row(1, starred=True), row(2, starred=False), row(3), row(4, starred=True, status="working"),
            row(5, starred=True, status="skipped"), row(6, status="dead")]
    ids = lambda f: sorted(r["id"] for r in ranking.rank(rows, [], f))  # noqa: E731
    assert ids({}) == [1, 2, 3, 4]
    assert ids({"starred_only": False}) == ids({"starred_only": None}) == [1, 2, 3, 4]
    assert ids({"starred_only": True}) == [1, 4]  # a hidden status still needs include_hidden
    assert ids({"starred_only": True, "include_hidden": True}) == [1, 4, 5]
    assert ids({"starred_only": True, "search": "row 4"}) == [4]
    assert ranking.passes(row(7, starred=1), {"starred_only": True}) is False  # only True counts, as in JS


@pytest.mark.parametrize("bad", [1, 0, "true", "yes", "", [True], {"on": True}])
def test_starred_only_rejects_non_booleans(bad):
    with pytest.raises(ValueError, match="starred_only"):
        ranking.normalize_filters({"starred_only": bad})


def test_make_filters_normalizes():
    f = ranking.make_filters(sources=["patents,ciphers"], years="1800-1950",
                             difficulty="easy,medium", budget_min="1,000", budget_max=100, category="cooling",
                             search=" mesh ")
    assert f == {"sources": ["patents", "ciphers"], "years": (1800, 1950),
                 "difficulty": ["easy", "medium"], "budget_min": 100, "budget_max": 1000,
                 "category": "cooling", "search": "mesh", "include_hidden": False, "starred_only": False}
    assert ranking.make_filters(sources="all")["sources"] == []
    assert ranking.make_filters(starred_only=True)["starred_only"] is True
    assert ranking.make_filters()["budget_min"] is None and ranking.make_filters()["budget_max"] is None


def test_market_counts_in_the_mean_and_money_boosts_it():
    base = dict(solvable_now=80, proof=70, payout=40, ownable=50, recognition=30, impact=60, crowded=20,
                cost_usd=0)
    r = row(**base, market=90)
    # nine fields: (80+70+40+90+50+30+60+80+100)/9 = 66.67
    assert mean(r) == 67
    # money: payout 4, market 4 -> (600 + 3*40 + 3*90) / 15 = 66.0
    assert mean(r, ["money"]) == 66
    assert ranking.weights(["money"])["market"] == 4.0 and ranking.weights(["money"])["payout"] == 4.0
    assert mean(row(**base, market=0), ["money"]) == 42  # 0 is a real score, not unknown


def test_unknown_market_leaves_the_mean():
    base = dict(solvable_now=80, proof=70, payout=40, ownable=50, recognition=30, impact=60, crowded=20,
                cost_usd=0)
    unknown = row(**base, market=None)
    missing = row(**base)  # an old row without the key at all
    # market's weight leaves both sums: the same as the eight-field score
    assert mean(unknown) == mean(missing) == 64  # 510 / 8 = 63.75
    assert mean(unknown, ["money"]) == 57  # (510 + 3*40) / 11, never 0 or 50 for market
    assert mean(unknown) != mean(row(**base, market=0))
    assert mean(unknown) != mean(row(**base, market=50))
    assert ranking.rank_values(unknown)["market"] is None
    assert ranking.rank_values(row(**base, market="junk"))["market"] is None
    assert ranking.rank_values(row(**base, market=float("nan")))["market"] is None


def test_patent_never_halves_market():
    r = row(ownable=80, market=80, obvious_combination=True)
    v = ranking.rank_values(r, ["patent"])
    assert v["ownable"] == 40 and v["market"] == 80


def test_option_aliases():
    assert ranking.normalize_options("best overall, Money") == ["overall", "money"]


def test_weights_payload():
    p = ranking.weights_payload(categories={"patents": ["cooling"]})
    assert p["base"] == BASE_WEIGHTS and p["rank_fields"] == list(RANK_FIELDS)
    assert set(p) >= {"base", "boosts", "rank_fields", "options", "difficulty", "sources",
                      "source_labels", "categories"}
    assert p["categories"] == {"patents": ["cooling"]}
    assert ranking.weights_payload()["categories"] is not None  # registry read never raises
