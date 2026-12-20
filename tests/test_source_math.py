"""Tests for archived.sources.math. No network: the dataset and the Lean files are served from text here."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest

from archived.sources import kourovka as K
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


def item(number, body, names="A. Person", after="", kind="para"):
    anchor = "p" + number.strip("∗♯").replace(".", "")
    return (f'<div id="{anchor}" class="ltx_{kind} ltx_minipage ltx_align_top"><p><span class="ltx_text ltx_font_bold">'
            f'{number}.</span> {body}</p><p><span class="ltx_text ltx_font_slanted">{names}</span></p><p>{after}</p></div>\n')


def tex(formula):
    return f'<math alttext="{formula}" display="inline"><mi>x</mi></math>'


def notebook(*items):
    """A page laid out like the real one, with invented problems."""
    return ('<a href="#S1">Problems from the 1st Issue (1965)</a><a href="#A">Archive of solved problems</a>'
            '<div>arXiv:1401.0300v7 [math.GR] 14 Dec 2026</div><h2>Problems from the 1st Issue (1965)</h2>'
            + "".join(items) + '<h2>Archive of solved problems</h2>' + item("1.99", "Is an odd group even?"))


ALL_SOLVED = notebook(item("∗1.1", "Is every odd group tidy?"))
MIXED = notebook(
    item("∗1.1", "Is every odd group tidy?"),
    item("1.2", f"(P. Elder). Let {tex('G')} be an odd group (A. Person, <i>J. Odd Groups</i>, <b>3</b> (1964), 1–9). "
                f"Is {tex('G')} tidy if {tex('|G| &lt; n')}?", after=f"This is true for {tex('n\\leqslant 3')}."),
    item("♯1.3", "Is every even group odd?", kind="logical-block"),
    item("2.1", "∗a) Is every tidy group odd? b) Is every tidy group even?", "A. Person, B. Person", "∗a) Yes, it is."),
)


def make(files=None, dataset=DATASET, log=None, notebook=ALL_SOLVED):
    def handler(req):
        url = str(req.url)
        if log is not None:
            log.append(url)
        if url == P.DATASET_URL and dataset is not None:
            return httpx.Response(200, text=dataset)
        if url == K.URL and notebook is not None:
            return httpx.Response(200, text=notebook)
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
    assert state["seen"] == ["erdos-1", "erdos-2", "erdos-3"] and M.ERDOS not in state["last_errors"]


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
    src = make(dataset=None, notebook=None)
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
    (r"${\mathbb{Z}}$ and $\{1, 2\}$ and $\sqrt[3]{n}$", "ℤ and {1, 2} and (n)^(1/3)"),
    (r"$\frac{n^{2}-1}{n-1}$ and $F^{{*}}$", "(n^2-1)/(n-1) and F^*"),
])
def test_statements_read_as_plain_text(tex, want):
    assert M.plain_math(tex) == want


def test_a_title_skips_lean_names_and_stays_short():
    assert M._headline("Is Erdos375Prop true? Every tree on $n$ vertices has the odd property.") == \
        "Every tree on n vertices has the odd property."
    assert len(M._headline("word " * 100)) <= M.TITLE_CHARS + 1


# ---- the Kourovka Notebook

def test_the_notebook_comes_after_the_erdos_problems_and_skips_the_solved():
    src = make(notebook=MIXED)
    first, state = src.fetch(4, {})
    assert [r.source_id for r in first] == ["erdos-3", "erdos-2", "erdos-1", "kourovka-1.2"]
    second, state = src.fetch(9, state)
    assert [r.source_id for r in second] == ["kourovka-1.3", "kourovka-2.1"] and state["last_errors"] == {}


def test_a_notebook_row_says_what_is_asked_by_whom_and_since_when():
    r = K.parse(MIXED, M.plain_math)[0]
    assert r.title == "Kourovka 1.2: Let G be an odd group. Is G tidy if |G| < n?"
    assert r.source == "math" and r.category == "group theory" and r.year == 1965
    assert r.link == "https://arxiv.org/html/1401.0300v7#p12"
    for part in ("Posed by A. Person.", "Still open in the edition of 14 Dec 2026.", "Statement: (P. Elder).", "Known so far: This is true for n ≤ 3."):
        assert part in r.excerpt
    assert make().prefilter(r) == (True, "still open in the Kourovka Notebook")


def test_a_half_solved_problem_is_named_after_its_open_half():
    r = K.parse(MIXED, M.plain_math)[-1]
    assert r.title == "Kourovka 2.1: Is every tidy group even?" and r.extra["partly_solved"]
    assert "[solved] a) Is every tidy group odd?" in r.excerpt and r.year == 2026  # no heading of its own: the newest issue


def test_a_problem_with_an_unchecked_ai_answer_is_set_aside():
    r = next(r for r in K.parse(MIXED, M.plain_math) if r.source_id == "kourovka-1.3")
    ok, why = make().prefilter(r)
    assert not ok and "AI answer" in why


def test_the_notebook_is_read_again_only_after_a_while():
    log = []
    src = make(notebook=MIXED, log=log)
    _, state = src.fetch(4, {})
    assert "notebook_read_on" not in state  # some are still waiting
    _, state = src.fetch(9, state)
    assert src.fetch(9, state)[0] == [] and log.count(K.URL) == 2
    src.fetch(9, {**state, "notebook_read_on": "2026-11-01"})
    assert log.count(K.URL) == 3


@pytest.mark.parametrize("page, why", [(None, "HTTP 500"), ("<html>something else</html>", "layout")])
def test_a_notebook_that_cannot_be_read_is_reported_and_tried_again(page, why):
    recs, state = make(notebook=page).fetch(9, {})
    assert len(recs) == 3 and why in state["last_errors"][K.ORIGIN] and "notebook_read_on" not in state


def test_the_notebook_still_comes_in_when_the_erdos_dataset_is_down():
    recs, state = make(dataset=None, notebook=MIXED).fetch(9, {})
    assert [r.source_id for r in recs] == ["kourovka-1.2", "kourovka-1.3", "kourovka-2.1"] and M.ERDOS in state["last_errors"]


@pytest.mark.parametrize("statement, want", [
    ("Let G be odd. Describe the tidy subgroups of G.", "Let G be odd. Describe the tidy subgroups of G."),
    ("Is every group of S. Example tidy? Is it odd?", "Is every group of S. Example tidy?"),
    ("Is a group tidy if it has an odd subgroup ∗a) of order 3? b) of order 5?",
     "Is a group tidy if it has an odd subgroup of order 5?"),
])
def test_notebook_titles(statement, want):
    assert K.headline(statement) == want


def test_a_long_notebook_title_is_cut():
    assert len(K.headline("word " * 100)) <= K.TITLE_CHARS + 1
