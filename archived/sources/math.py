"""Mathematics: open Erdős problems that carry no prize (those with one belong to the prizes source), then
the Kourovka Notebook, the running list of open questions in group theory (see kourovka.py).

The open erdosproblems dataset says what is still open; the statement comes from the matching
formal-conjectures file, so a row can say what the problem asks instead of only its number.
erdosproblems.com itself is only linked to. First come the ones a finite computation would settle,
then the ones the fewest people have discussed. Famous conjectures are left out on purpose: the
whole field is on them already. All of it is untrusted text: stored, never run.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import replace
from typing import Any

from archived.models import RawRecord
from archived.sources import kourovka
from archived.sources import prizes as P
from archived.sources.base import SourceUnavailable
from archived.sources.ciphers import clean_text
from archived.sources.wikitopics import WikiTopicSource

ERDOS = "erdosproblems"
TITLE_CHARS = 150
MAX_LEAN_FAILURES = 3  # in a row, then the run stops and the rest waits for the next one
NOTEBOOK_DAYS = 30  # once every problem in the notebook is in, look for a new edition this often
FINITE_STATES = frozenset({"falsifiable", "verifiable", "decidable"})  # one finite check would settle it
_TAG_FIELD = {"set theory": "logic"}  # the prize list's word for it -> ours

# The commonest LaTeX in a statement, as plain signs, so a title reads as a sentence.
_TEX = {
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "ll": "≪", "gg": "≫", "in": "∈",
    "notin": "∉", "subset": "⊂", "subseteq": "⊆", "cup": "∪", "cap": "∩", "infty": "∞", "to": "→",
    "rightarrow": "→", "sum": "∑", "prod": "∏", "int": "∫", "cdot": "·", "times": "×", "pm": "±", "sim": "~",
    "approx": "≈", "equiv": "≡", "mid": "|", "ldots": "…", "cdots": "…", "dots": "…", "forall": "∀", "exists": "∃",
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ",
    "eta": "η", "theta": "θ", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "pi": "π", "rho": "ρ",
    "sigma": "σ", "tau": "τ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω", "ell": "ℓ",
    "Gamma": "Γ", "Delta": "Δ", "Omega": "Ω", "Sigma": "Σ", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈",
    "rceil": "⌉", "lvert": "|", "rvert": "|", "aleph": "ℵ", "quad": " ", "qquad": " ", "left": "", "right": "",
    "big": "", "Big": "", "bigl": "", "bigr": "", "limits": "", "displaystyle": "", "backslash": "∖", "setminus": "∖",
    "leqslant": "≤", "geqslant": "≥", "langle": "⟨", "rangle": "⟩", "prime": "′", "cong": "≅", "simeq": "≃",
    "oplus": "⊕", "otimes": "⊗", "rtimes": "⋊", "ltimes": "⋉", "circ": "∘", "ast": "*", "star": "⋆", "wr": "≀",
    "varnothing": "∅", "emptyset": "∅", "bigcap": "⋂", "bigcup": "⋃", "lhd": "◁", "vartriangleleft": "◁",
    "trianglelefteq": "⊴", "unlhd": "⊴", "mapsto": "↦", "partial": "∂", "nmid": "∤", "wedge": "∧", "vee": "∨",
    "supset": "⊃", "Leftrightarrow": "⇔", "longrightarrow": "→", "Phi": "Φ", "Psi": "Ψ", "Lambda": "Λ",
    "Theta": "Θ", "Pi": "Π", "xi": "ξ", "vartheta": "θ",
}
_LEAN_NAME = re.compile(r"\bErdos\d+\w*")  # a name from the Lean file says nothing to a reader
_SETS = {"N": "ℕ", "Z": "ℤ", "Q": "ℚ", "R": "ℝ", "C": "ℂ"}


def _powers(s: str) -> str:
    """x^{2} -> x^2 and x_{k+1} -> x_(k+1)."""
    return re.sub(r"([\^_])\{([^{}]*)\}", r"\1(\2)", re.sub(r"([\^_])\{([^{}])\}", r"\1\2", s))


def plain_math(text: str) -> str:
    """A LaTeX statement as one readable line. Signs it does not know stay as their name."""
    s = clean_text(text)
    s = re.sub(r"\\mathbb\s*\{?\s*([A-Z])\s*\}?", lambda m: _SETS.get(m.group(1), m.group(1)), s)
    s = re.sub(r"\\(?:text|textrm|textit|mathrm|mathcal|mathbf|mathfrak|operatorname|emph)\*?\s*\{([^{}]*)\}", r"\1", s)
    s = _powers(s)  # first, because a fraction is only read when nothing inside it has braces
    s = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}",
               lambda m: "/".join(p if re.fullmatch(r"[\w.]+", p) else f"({p})" for p in m.groups()), s)
    s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r"√(\1)", s)
    s = re.sub(r"\\sqrt\s*\[(\w+)\]\s*(?:\{([^{}]*)\}|(\w))", lambda m: f"({m.group(2) or m.group(3)})^(1/{m.group(1)})", s)
    s = re.sub(r"\\[dt]?binom\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"C(\1, \2)", s)
    s = re.sub(r"\\pmod\s*(?:\{([^{}]*)\}|(\w))", lambda m: f"(mod {m.group(1) or m.group(2)})", s)
    s = re.sub(r"\\([A-Za-z]+) ?", lambda m: _TEX.get(m.group(1), m.group(1) + " "), s)
    for _ in range(2):  # once more for braces inside braces
        s = re.sub(r"(?<![\\^_])\{([^{}\\]*)\}", r"\1", _powers(s))  # only grouping; a set's braces have a backslash
    s = re.sub(r"\\([{}%$#&_])", r"\1", s).replace("\\,", " ").replace("\\;", " ").replace("\\!", "")
    s = re.sub(r"\\+", " ", s.replace("$", "").replace("`", "").replace("**", ""))
    s = re.sub(r"\s*([≤≥≠≪≫∈∉⊂⊆∪∩→×≈≡])\s*", r" \1 ", s)
    return re.sub(r"\s+([,.;:?!)])", r"\1", re.sub(r"\s+", " ", s)).strip()


def _headline(statement: str) -> str:
    """The question a statement asks (else how it starts), short enough for a row."""
    parts = [p for p in re.split(r"(?<=[.?!])\s+(?=[A-Z])", plain_math(statement)) if not _LEAN_NAME.search(p)]
    s = next((p for p in parts if p.endswith("?") and len(p) >= 25), " ".join(parts))
    return s if len(s) <= TITLE_CHARS else s[:TITLE_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def erdos_record(entry: dict[str, Any], lean: dict[str, Any]) -> RawRecord | None:
    """One dataset entry without a prize -> RawRecord. Link, number and labels are the dataset's."""
    rec = P.erdos_record(entry, lean)
    if rec is None:
        return None
    x = {k: v for k, v in rec.extra.items() if not k.startswith("prize") and v not in (None, "", [])}
    statement = lean.get("statement") or ""
    named = rec.title.partition(": ")[2]
    title = f"Erdős #{x['number']}" + (f": {named}" if named else f": {_headline(statement)}" if statement else "")
    parts = [f"Erdős problem #{x['number']}, listed as {x.get('informal_status') or 'open'} in the erdosproblems database."]
    if statement:
        parts.append("Statement: " + plain_math(statement))
    if lean.get("prose") and lean["prose"] not in statement:
        parts.append(plain_math(lean["prose"]))
    if x.get("tags"):
        parts.append("Tags: " + ", ".join(x["tags"]) + ".")
    category = _TAG_FIELD.get(rec.category, rec.category)
    return replace(rec, source="math", title=clean_text(title, 200), excerpt=clean_text(" ".join(parts), 1500),
                   category=category if category in MathSource.categories else "other math", extra=x)


def _order(entry: dict[str, Any]) -> tuple[int, int, int]:
    """Settled by a finite check first, then the least discussed."""
    forum = entry.get("forum")
    posts = P._int_or_none(forum.get("posts")) if isinstance(forum, dict) else None
    finite = (P._state(entry.get("informal_status")) or "").lower() in FINITE_STATES
    return 0 if finite else 1, posts or 0, P._int_or_none(entry.get("number")) or 0


class MathSource(WikiTopicSource):
    """Shares only the import format and the offline seed with the Wikipedia sources; reads no Wikipedia list."""

    name = "math"
    categories = ("number theory", "combinatorics", "graph theory", "geometry", "topology", "algebra", "analysis",
                  "logic", kourovka.CATEGORY, "other math")
    guidance = (
        "Source: math (open Erdős problems with no prize attached).",
        "proof: a complete proof, or an explicit counterexample or example that a computer can check, settles it. If "
        "statement_formalized is yes, a machine-checked (Lean) proof is a strong, cheap verification path.",
        "achievable: judge the statement itself. Famous central conjectures are out of reach: score them very low. Narrow, "
        "little-known questions can be within reach. informal_status 'falsifiable' means one finite counterexample would "
        "settle it, 'verifiable' means one finite example would, 'decidable' means a finite computation would.",
        "solvable_now: modern enablers are cheap large-scale computer search, SAT solvers, proof assistants and AI help with proofs.",
        "payout: no prize is stated, so it is about 0. market: a theorem is not a product; score it low unless the text names a use.",
        "recognition: a named, numbered problem of Erdős is credited publicly when solved; more for a well-known one.",
        "crowded: few forum_posts means few people are on it; a problem with its own Wikipedia page is crowded.",
        "cost_usd: compute and tooling only. why_it_died: usually UNKNOWN or MISSING_ENABLER, never PHYSICS_LIMITED.",
    )

    # ---- fetch

    def fetch(self, limit: int, state: dict[str, Any]) -> tuple[list[RawRecord], dict[str, Any]]:
        state = json.loads(json.dumps(state or {}))
        seen, limit, today = set(state.get("seen") or []), max(int(limit), 0), self._today()
        errors: dict[str, str] = {}
        out, read = self._erdos(limit, seen, errors) if limit else ([], True)
        last_read = state.get("notebook_read_on")
        if len(out) < limit and not (last_read and (today - dt.date.fromisoformat(last_read)).days < NOTEBOOK_DAYS):
            waiting = self._notebook(seen, errors)
            out += waiting[: limit - len(out)]
            if kourovka.ORIGIN not in errors and all(r in out for r in waiting):
                state["notebook_read_on"] = today.isoformat()
        if not read and not out:
            out = [r for r in self._seed_records() if r.source_id not in seen][:limit]
            if not out:
                raise SourceUnavailable("The Erdős problems dataset could not be read and the offline math seed is used up. "
                                        f"Check the network and try again. Last error: {errors[ERDOS]}")
            state["offline_fallback_on"] = today.isoformat()
        state["seen"] = sorted({*seen, *(r.source_id for r in out)})
        state["last_errors"] = errors
        state["last_fetch_on"] = today.isoformat()
        return out, state

    def _web(self) -> P.PrizesSource:
        """The prizes reader: it checks robots.txt and waits between two requests."""
        return P.PrizesSource(client=self._client, sleep=self._sleep,
                              delay=1.0 if self._gap is None else min(self._gap, 1.0))

    def _close(self, web: P.PrizesSource) -> None:
        if self._client is None and web._client is not None:
            web._client.close()

    def _notebook(self, seen: set[str], errors: dict[str, str]) -> list[RawRecord]:
        """Every problem the Kourovka Notebook still lists as open and that is not in yet, oldest first."""
        web = self._web()
        try:
            records = kourovka.parse(web._get_text(kourovka.URL), plain_math)
            if not records:
                errors[kourovka.ORIGIN] = f"no open problem found at {kourovka.URL}; its layout may have changed"
            return [r for r in records if r.source_id not in seen]
        except SourceUnavailable as e:
            errors[kourovka.ORIGIN] = str(e).partition(" Setup: ")[0].removeprefix("prizes: ")
            return []
        finally:
            self._close(web)

    def _erdos(self, room: int, seen: set[str], errors: dict[str, str]) -> tuple[list[RawRecord], bool]:
        """New open problems without a prize, and whether the dataset was read. `errors` gets what went wrong."""
        web = self._web()
        out: list[RawRecord] = []
        try:
            try:
                entries = P.parse_problems_yaml(web._get_text(P.DATASET_URL))
            except (SourceUnavailable, ValueError) as e:
                errors[ERDOS] = str(e)
                return out, False
            todo = sorted((e for e in entries
                           if P._erdos_open(e) and P.parse_prize(e.get("prize"))[0] is None
                           and P._state(e.get("formalized")) == "yes"  # else there is only a number to show
                           and f"erdos-{str(e.get('number', '')).strip()}" not in seen), key=_order)
            failures = 0
            for e in todo:
                if len(out) >= room:
                    break
                number = str(e.get("number", "")).strip()
                try:
                    lean = P.parse_lean(web._get_text(P.LEAN_RAW_URL.format(number=number)), number)
                except SourceUnavailable as err:
                    failures += 1  # not marked as seen, so the next run tries it again
                    if failures >= MAX_LEAN_FAILURES:
                        errors[ERDOS] = str(err)
                        return out, True
                    continue
                failures = 0
                rec = erdos_record(e, lean)
                if rec is not None:
                    out.append(rec)
            return out, True
        finally:
            self._close(web)

    # ---- scoring hooks

    def prefilter(self, rec: RawRecord) -> tuple[bool, str]:
        x = rec.extra or {}
        if not rec.link or not rec.source_id:
            return False, "missing source id or link"
        if x.get("ai_answer"):
            return False, "an AI answer has been put forward and waits to be checked"
        if x.get("origin") == kourovka.ORIGIN:
            return True, "still open in the Kourovka Notebook"
        if x.get("origin") != ERDOS:  # an imported row: nothing to check it against but its own text
            return (True, "imported") if rec.excerpt else (False, "no statement to judge it by")
        state = str(x.get("informal_status") or "").lower()
        if state not in P.OPEN_STATES:
            return False, f"settled: listed as {state or 'unknown'} in the erdosproblems database"
        if str(x.get("lean_category") or "").startswith("research solved"):
            return False, "settled: marked solved in formal-conjectures"
        if "Statement: " not in rec.excerpt:
            return False, "no statement to judge it by, only a number"
        return True, "open Erdős problem, no prize"

    def code_signals(self, rec: RawRecord) -> dict[str, Any]:
        x = rec.extra or {}
        sig: dict[str, Any] = {"has_wikipedia": bool(x.get("wikipedia_url")) or "wikipedia.org/" in (rec.link or "")}
        for k in ("origin", "informal_status", "statement_formalized", "forum_posts", "forum_proof_claims", "tags",
                  "lean_statement_url"):
            if x.get(k) not in (None, "", []):
                sig[k] = x[k]
        if rec.year is not None:
            sig["year_first_recorded"] = rec.year
        return sig


SOURCE = MathSource()
