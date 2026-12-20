"""Tests for archived.sources.math. No network: the dataset and the Lean files are served from text here."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest

from archived.sources import math as M
from archived.sources import prizes as P
from archived.sources.base import SourceUnavailable


def entry(number, state="open", prize="no", formal="unformalized", formalized="yes", posts=0):
    return (f'- number: "{number}"\n  prize: "{prize}"\n  informal_status:\n    state: "{state}"\n'
            f'  formal_status:\n    state: "{formal}"\n  status:\n    state: "{state}"\n'
            f'  formalized:\n    state: "{formalized}"\n  forum:\n    posts: {posts}\n  tags: ["graph theory"]\n\n')


DATASET = "".join([
    entry(1, posts=9), entry(2, posts=2), entry(3, "falsifiable", posts=30),
    entry(4, "proved"), entry(5, prize="$500"), entry(6, formal="Lean"), entry(7, formalized="no"),
])


def lean(number, docstring=r"Is it true that every graph on $n \geq 3$ vertices has the odd property?", category="research open"):
    return (f"/-!\n# Erdős Problem {number}\n-/\n\nnamespace Erdos{number}\n\n/-- {docstring} -/\n"
            f"@[category {category}, AMS 5]\ntheorem erdos_{number} : answer(sorry) ↔ True := by\n  sorry\n")


def make(files=None, dataset=DATASET, log=None):
    def handler(req):
        url = str(req.url)
        if log is not None:
            log.append(url)
        if url == P.DATASET_URL and dataset is not None:
            return httpx.Response(200, text=dataset)
        for n in range(1, 8):
            if url == P.LEAN_RAW_URL.format(number=n):
                text = (files or {}).get(n, lean(n))
                return httpx.Response(200, text=text) if text else httpx.Response(500)
        return httpx.Response(404 if url.endswith("robots.txt") else 500)

    return M.MathSource(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None,
                        min_interval=0, today=lambda: dt.date(2026, 12, 20))


def test_open_ones_without_a_prize_the_checkable_and_least_discussed_first():
    log = []
    recs, state = make(log=log).fetch(10, {})
    assert [r.source_id for r in recs] == ["erdos-3", "erdos-2", "erdos-1"]
    assert not any("erdosproblems.com" in u for u in log)  # only linked to, never read
    r = recs[0]
    assert r.source == "math" and r.link == "https://www.erdosproblems.com/3" and r.category == "graph theory"
    assert r.title == "Erdős #3: Is it true that every graph on n ≥ 3 vertices has the odd property?"
    assert "Statement: " in r.excerpt and not any(k.startswith("prize") for k in r.extra)
    assert state["seen"] == ["erdos-1", "erdos-2", "erdos-3"] and state["last_errors"] == {}


def test_a_second_run_goes_on_where_the_first_stopped():
    src = make()
    first, state = src.fetch(2, {})
    second, state = src.fetch(2, state)
    assert [r.source_id for r in first + second] == ["erdos-3", "erdos-2", "erdos-1"]
    assert src.fetch(5, state)[0] == []


def test_an_unreadable_statement_file_is_tried_again_next_time():
    recs, state = make({2: None}).fetch(10, {})
    assert [r.source_id for r in recs] == ["erdos-3", "erdos-1"] and "erdos-2" not in state["seen"]
    assert [r.source_id for r in make().fetch(10, state)[0]] == ["erdos-2"]


def test_it_stops_after_a_few_failures_in_a_row_and_says_so():
    recs, state = make({1: None, 2: None, 3: None}).fetch(10, {})
    assert recs == [] and "HTTP 500" in state["last_errors"][M.ERDOS]


def test_offline_uses_the_seed_then_says_it_is_used_up():
    src = make(dataset=None)
    recs, state = src.fetch(100, {})
    assert len(recs) >= 15 and state["offline_fallback_on"] == "2026-12-20"
    for r in recs:
        assert src.prefilter(r)[0], r.title
        assert r.category in src.categories and r.extra["verified_url"].startswith("https://") and r.extra["verified_on"]
    with pytest.raises(SourceUnavailable):
        src.fetch(100, state)


@pytest.mark.parametrize("files, why", [
    ({3: lean(3, category="research solved")}, "solved"),
    ({3: "/-!\n# Erdős Problem 3\n-/\n"}, "no statement"),
])
def test_prefilter_drops_the_solved_and_the_unreadable(files, why):
    src = make(files)
    ok, reason = src.prefilter(next(r for r in src.fetch(1, {})[0]))
    assert not ok and why in reason


def test_a_problem_closed_since_is_dropped():
    src = make()
    rec = src.fetch(1, {})[0][0]
    rec.extra["informal_status"] = "proved"
    assert not src.prefilter(rec)[0]


@pytest.mark.parametrize("tex, want", [
    (r"$\tau(G) \leq n - H(n)$", "τ(G) ≤ n - H(n)"),
    (r"$\binom{n}{i}$ and $\frac{n}{2}$ and $\sqrt{n}$", "C(n, i) and n/2 and √(n)"),
    (r"$n \equiv 7 \pmod{25}$ in $\mathbb{Z}$", "n ≡ 7 (mod 25) in ℤ"),
    (r"$x_{k+1} < x^{2}$", "x_(k+1) < x^2"),
])
def test_statements_read_as_plain_text(tex, want):
    assert M.plain_math(tex) == want


def test_a_title_skips_lean_names_and_stays_short():
    assert M._headline("Is Erdos375Prop true? Every tree on $n$ vertices has the odd property.") == \
        "Every tree on n vertices has the odd property."
    assert len(M._headline("word " * 100)) <= M.TITLE_CHARS + 1
