"""The Kourovka Notebook: open questions in group theory, collected since 1965, read from arXiv.

One page holds every problem. A star in front of a number means it is solved, a sharp sign means an
AI answer has been put forward that nobody has confirmed yet. Solved ones are skipped here; the ones
with an unconfirmed answer are kept but marked, and the math source sets them aside.
The page is untrusted text: only read, never run. The math source does the fetching.
"""

from __future__ import annotations

import html
import re
from typing import Callable

from archived.models import RawRecord
from archived.sources.ciphers import clean_text

ORIGIN = "kourovka"
URL = "https://arxiv.org/html/1401.0300"  # always the newest version
CATEGORY = "group theory"
TITLE_CHARS = 150
SOLVED, AI_ANSWER = "∗", "♯"  # the notebook's own marks

_BLOCK = re.compile(r'<div id="([^"]*)" class="(?:ltx_para|ltx_logical-block) ltx_minipage')
_HEADING = re.compile(r"Problems from the (\d+)\w\w Issue \((\d{4})\)")
_END = re.compile(r">\s*Archive of solved problems\s*<", re.I)
_STAMP = re.compile(r"arXiv:1401\.0300(v\d+)[^<]{0,40}?(\d{1,2} [A-Z][a-z]{2} \d{4})")
_MATH = re.compile(r"<math\b([^>]*)>.*?</math>", re.S)
_NAMES = re.compile(r'<span[^>]*class="[^"]*\bltx_font_slanted\b[^"]*"[^>]*>(.*?)</span>', re.S)
_NUMBER = re.compile(rf"^([{SOLVED}{AI_ANSWER}]*)(\d{{1,2}})\.(\d{{1,3}})\.\s*")
_ACCENTS = {"overline": "\u0304", "bar": "\u0304", "hat": "\u0302", "widehat": "\u0302", "tilde": "\u0303", "widetilde": "\u0303"}
_SENTENCE = re.compile(  # a full stop after one letter may be an initial ("S. Sidki"), unless a sentence clearly starts
    r"(?:(?<=\?)|(?<=[A-Za-z0-9)\]}…]{2}\.)|(?<=[0-9)\]}…]\.))\s+(?=[A-Z])"
    r"|(?<=\s[A-Za-z]\.)\s+(?=(?:Is|Are|Does|Do|Let|Can|Must|If|Suppose|What|Which|The|It|For|Find|Describe|Prove|In|Then)\b)")
_TASK = re.compile(r"(?:Describe|Find|Prove|Construct|Classify|Determine|Characterize|Study|Investigate|Estimate|Conjecture)\b")


def _text(fragment: str) -> str:
    """Page markup -> one line of text, with each formula as its LaTeX between dollar signs."""
    def formula(m: re.Match[str]) -> str:
        alt = re.search(r'\balttext="([^"]*)"', m.group(1))
        return f"${alt.group(1)}$" if alt else ""  # still escaped, so "<" in a formula is not taken for a tag

    s = re.sub(r"<[^>]+>", "", _MATH.sub(formula, fragment))
    return clean_text(_HEADING.sub("", re.sub(r"\$[^$]+\$", lambda m: _tidy(m.group(0)), html.unescape(s))))


def _tidy(tex: str) -> str:
    """Drop spacing and fonts from a formula, so that only what a reader needs is left."""
    s = re.sub(r"\\[hv]?skip\s*-?[\d.]+\s*(?:pt|em|mu|cm|mm|ex)\b|\\penalty\s*-?\d+|\\vphantom\s*\{[^{}]*\}|\\!", "", tex)
    s = re.sub(r"\\(?:rm|it|bf|sf|tt|boldsymbol|mathop|mathscr|mathfrak|mathcal|mathbf|mathrm|mathtt|textbf|mbox|hbox|text|"
               r"operatorname\*?)(?![A-Za-z])\s*", "", s)
    s = re.sub(r"\\(overline|bar|widehat|hat|widetilde|tilde)\s*(?:\{\s*([A-Za-z]{1,4})\s*\}|([A-Za-z]))",
               lambda m: "".join(c + _ACCENTS[m.group(1)] for c in m.group(2) or m.group(3)), s)
    while (t := re.sub(r"(?<![\^_A-Za-z}\\])\{([^{}\\]*)\}", r"\1", s)) != s:  # braces that only group
        s = t
    return s


def _without_citations(s: str) -> str:
    """Drop every bracketed group that holds a year: a reference, not part of the question."""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(s):
        if ch == "(":
            if depth == 0:
                out.append(s[start:i])
                start = i
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0:
                group = s[start:i + 1]
                out.append("" if re.search(r"\b(?:1[89]|20)\d\d\b", group) else group)
                start = i + 1
    return re.sub(r"\s+([,.;:?])", r"\1", re.sub(r"\s+", " ", "".join(out) + s[start:])).strip()


def _parts(s: str) -> list[str]:
    """Split at the labels "a)", "b)": a closing bracket that nothing opened, after one letter."""
    cuts, depth = [0], 0
    for i, ch in enumerate(s):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif ch == ")" and (m := re.search(rf"(?:^|(?<=\s))[{SOLVED}{AI_ANSWER}]*[a-z]$", s[:i])):
            cuts.append(m.start())
    return [p for a, b in zip(cuts, [*cuts[1:], len(s)]) if (p := s[a:b].strip())]


def headline(statement: str) -> str:
    """The first question still open in a statement (else the task it sets), short enough for a row.

    What comes before the question is kept when it fits, because it says what the letters stand for.
    """
    s = re.sub(r"^\([^()]*\)\.?\s*", "", _without_citations(statement))  # "(P. Hall)." says who asked first
    parts = [re.sub(r"^[a-z]\) ?", "", p) for p in _parts(s) if p[0] not in SOLVED + AI_ANSWER]
    sentences = [x for p in parts for x in _SENTENCE.split(p) if x]
    at = next((i for i, x in enumerate(sentences) if x.endswith("?")), None)
    if at is None:
        at = next((i for i, x in enumerate(sentences) if _TASK.match(x)), None)
    pick = " ".join(sentences) if at is None else sentences[at]
    for before in reversed(sentences[:at or 0]):
        if len(before) + 1 + len(pick) > TITLE_CHARS and not pick[0].islower():  # a lower case start needs its sentence
            break
        pick = f"{before} {pick}"
    return pick if len(pick) <= TITLE_CHARS else pick[:TITLE_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def parse(page: str, plain: Callable[[str], str]) -> list[RawRecord]:
    """Every problem not marked as solved, oldest first. `plain` turns LaTeX into readable text."""
    ends = list(_END.finditer(page))  # the contents list names it too, so the last one is the section itself
    page = page[:ends[-1].start()] if ends else page
    starts = list(_BLOCK.finditer(page))
    if not starts:
        return []
    years = {int(n): int(y) for n, y in _HEADING.findall(page)}  # a later heading (above the problems) wins
    stamp = _STAMP.search(page)
    version, dated = stamp.groups() if stamp else ("", "")
    out: list[RawRecord] = []
    for m, following in zip(starts, [*starts[1:], None]):
        block = page[m.start():following.start() if following else len(page)]
        names = list(_NAMES.finditer(block))
        body = _text(block[:names[0].start()] if names else block)
        number = _NUMBER.match(body)
        if number is None or SOLVED in number.group(1):
            continue
        issue, label = int(number.group(2)), f"{number.group(2)}.{number.group(3)}"
        statement = plain(body[number.end():])
        posed_by = clean_text(_text(names[0].group(1)), 200) if names else ""
        comment = plain(_text(block[names[-1].end():])) if names else ""
        year = years.get(issue) or (int(dated[-4:]) if dated else None)  # the newest issue has no heading with a year
        extra = {"origin": ORIGIN, "number": label, "issue": issue, "posed_by": posed_by,
                 "notebook_version": version, "notebook_date": dated,
                 "ai_answer": "unconfirmed" if number.group(1) else "",
                 "partly_solved": SOLVED in statement or SOLVED in comment}
        lead = f"Problem {label} in the Kourovka Notebook, the running list of open questions in group theory."
        if posed_by:
            lead += f" Posed by {posed_by.rstrip('.')}."
        lead += f" Still open in the edition of {dated}." if dated else " Still listed as open."
        parts = [lead, "Statement: " + _spell_marks(statement)]
        if comment:
            parts.append("Known so far: " + _spell_marks(comment))
        out.append(RawRecord(
            source="math", source_id=f"kourovka-{label}", title=clean_text(f"Kourovka {label}: {headline(statement)}", 200),
            year=year, link=f"{URL}{version}#{m.group(1)}", excerpt=clean_text(" ".join(parts), 1500),
            category=CATEGORY, extra={k: v for k, v in extra.items() if v not in (None, "", False)}))
    return out


def _spell_marks(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace(SOLVED, " [solved] ").replace(AI_ANSWER, " [unconfirmed AI answer] ")).strip()
