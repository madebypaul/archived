"""Forgotten loose ends: old laboratory reports and papers that say themselves they were stumped.

The feed is OSTI.gov, the US energy department's free archive of research reports. It needs no
key. We ask for reports from 1940 to 1975 whose abstract says something went unexplained, read
them oldest first, and keep only those where

- one sentence of the abstract says so in plain words (``open_text``), and
- the report is about nature, not about running a plant, a budget or a patient, and
- the sentence is not about an old puzzle that this same report explains.

Nothing is invented: title, date, link and text come from the archive. Titles typed in capitals
are put into normal case and the archive's typing marks ("$sup 3$", "/sub 2/") become plain text.
Requests go one at a time with a pause (``ARCHIVED_OSTI_MIN_INTERVAL``, default 2 s).
"""

from __future__ import annotations

import os
import re
from datetime import date
from typing import Any

from archived.models import RawRecord
from archived.sources.ciphers import _Polite, _Unreachable, clean_text, scrub_contacts

OSTI_HOST = "www.osti.gov"
OSTI_API = f"https://{OSTI_HOST}/api/v1/records"
ORIGIN = "osti"
CATEGORY = "forgotten report"
PAGE_ROWS = 100
REFRESH_DAYS = 90
EXCERPT_CHARS = 1200
# The forgotten years first, the newer ones only when those are used up.
WINDOWS = (("01/01/1940", "12/31/1969"), ("01/01/1970", "12/31/1975"))
PHRASES = ("unexplained", "unknown origin", "mystery", "mysterious", "puzzling", "not understood", "not well understood",
           "not fully understood", "no explanation", "no satisfactory explanation", "not been explained",
           "could not be explained", "cannot be explained", "difficult to explain", "unidentified line", "unaccounted",
           "discrepancy remains")
QUERY = "description:(" + " OR ".join(f'"{p}"' for p in PHRASES) + ")"

_ADV = (r"(?:yet |been |fully |well |completely |clearly |adequately |satisfactorily |readily |at present |presently |entirely |"
        r"properly |really )*")
_STUCK = re.compile(
    rf"\bunexplained\b|\b(?:is|are|was|were|has|have|remains?|still|yet) (?:still |as yet )?not {_ADV}(?:understood|explained)\b|"
    rf"\bnot {_ADV}understood\b|"
    r"\bno (?:satisfactory |adequate |good |simple |plausible |theoretical |convincing |obvious |ready |reasonable |real |known |"
    r"complete |definite |other )*explanation\b|\b(?:defies|defied|defy) (?:\w+ )?explanation\b|\bunknown origin\b|"
    r"\b(?:origin|cause|reason|nature) (?:\w+ ){0,6}(?:is|are|remains?) (?:still |as yet )?"
    r"(?:unknown|not known|uncertain|obscure|unclear|a mystery)\b|"
    r"\b(?:is|are|remains?|most|rather|somewhat|still|very|a|the) puzzl(?:e|es|ing)\b|\bmyster(?:y|ious)\b|"
    r"\bunidentified (?:\w+ ){0,2}(?:lines?|bands?|peaks?|activit(?:y|ies)|emission|radiation|particles?|features?|signals?|"
    r"sources?|resonances?)\b|\bdiscrepanc(?:y|ies) (?:\w+ ){0,4}(?:remains?|persists?|unresolved)\b|"
    r"\b(?:cannot|can not|could not) (?:at present |yet |now |so far )?be (?:\w+ )?(?:explained|accounted for|reconciled)\b|"
    r"\bdifficult to (?:explain|understand|reconcile)\b|\bunaccounted\b|\bunaccountabl[ey]\b", re.I)
# An old puzzle that this same report settles, or a remark about the method.
_SETTLED_HERE = re.compile(
    r"\b(?:previously|hitherto|heretofore|formerly|earlier) (?:unexplained|not understood|puzzling|mysterious)\b|"
    r"\b(?:explain(?:s|ed)?|accounts? for) (?:the|a|an|some|several|many) (?:\w+ ){0,3}(?:puzzl|unexplained|myster)|"
    r"\b(?:resolve|solve|clear up|remove)[sd]? (?:the|a|this|some) (?:\w+ ){0,4}(?:puzzl|myster|discrepanc)|"
    r"\bremove[sd]? (?:the|some) unexplained\b|\bleak(?:s|age)?\b", re.I)
# A lab report needs more than a model that does not fit: something was seen and nobody knew what it was.
_STRANGE = re.compile(
    r"\bunexplained (?:\w+ ){0,3}(?:phenomen\w+|activit\w+|lines?|bands?|peaks?|events?|increases?|decreases?|bursts?|pulses?|"
    r"signals?|radiation|emission|radioactivity|losses|loss|behaviou?r|effects?|anomal\w+|explosions?|oscillations?|glow|"
    r"luminescence|noise|particles?|tracks?|periodicit\w+|variations?|fluctuations?)\b|"
    r"\b(?:of|is|an?|has|have|with) (?:\w+ ){0,2}unknown origin\b|"
    r"\b(?:origin|source|cause|nature) (?:\S+ ){0,16}(?:is|are|was|were|remains?|remained) (?:still |as yet |yet )?"
    r"(?:unknown|not known|unexplained|obscure|a mystery)\b|"
    r"\bunidentified (?:\w+ ){0,3}(?:lines?|bands?|peaks?|activit\w+|emission|radiation|particles?|signals?|sources?)\b|"
    r"\bno (?:satisfactory |adequate |plausible |known |obvious )?explanation (?:has|have|had|can|could) (?:yet |so far )?be(?:en)? "
    r"(?:found|offered|given)\b|\b(?:events?|phenomen\w+) (?:\w+ ){0,2}(?:cannot|can not|could not) be explained\b|"
    r"\b(?:cannot|can not|could not) be explained by any (?:known|of the)\b|"
    r"\b(?:a|the|this|remains?) (?:\w+ )?mystery\b|\bmysterious \w+|\b(?:defies|defied|defy) (?:\w+ )?explanation\b", re.I)
# Seen in nature rather than made in a lab: the kind of report where an odd reading can still mean something.
_NATURE = re.compile(
    r"\b(?:atmospher\w+|stratospher\w+|troposph\w+|balloons?|rainwater|rainfall|air samples?|weather|lightning|earthquakes?|seism\w+|"
    r"geolog\w+|geophys\w+|geochem\w+|geomagnet\w+|lavas?|volcan\w+|geysers?|hot springs?|brines?|tektites?|meteorit\w+|"
    r"oceans?|seawater|lakes?|minerals?|rocks?|craters?|air ?showers?|whistlers?|natural radio\w+|earth's)\b", re.I)
# Laboratory bookkeeping: a number that a model misses by a little.
_DULL = re.compile(
    r"\b(?:cross sections?|alloys?|polymer\w*|decay schemes?|level schemes?|energy levels|branching|shell model|optical model|"
    r"angular (?:distributions?|correlations?)|polarization|scattering|stripping|superconduct\w*|resistivity|heat capacity|"
    r"specific heat|thermal conductivity|diffusion|creep|corrosion|irradiated|radiation damage|annealing|hardening|dislocations?|"
    r"knight shift|hyperfine|band structure|phonons?|lattice|magnetoresistance|susceptibility|solvent extraction|complexes|"
    r"ion exchange|adsorption|catalys\w+|kinetics|radiolysis|g-?values?|hyperons?|mesons?|pions?|kaons?|baryons?|regge|"
    r"form factors?|partial waves?|uranium dioxide|plutonium|graphites?|reactors?|temperature coefficients?|castings?|"
    r"equilibria|elastic|thesis|bremsstrahlung|giant resonance|laves|steam|nucleus|isotope effects?|valency|heat transfer|spectroscopic strengths?|neutral currents?|technical report|final report|computers?)\b", re.I)
# About theory, or too weak a doubt even for the sky and the earth.
_THEORY_TITLE = re.compile(r"\b(?:theor\w+|models?|calculations?|dynamics|missing mass|studies\. [IVX]+)\b", re.I)
_WEAK = re.compile(r"\bdifficult to (?:explain|understand|reconcile)\b|\bnot (?:\w+ ){0,2}understood\b|\bno simple explanation\b", re.I)
# Reports about plants, people, paperwork and safety.
_OFF_SUBJECT = re.compile(
    r"biolog|medic|health|petroleum|management|military|weapon|personnel|planning|legislat|economic|policy|reactor tech|"
    r"specific nuclear reactors|general studies of nuclear|hanford|hapo\b|\bcoal\b|natural gas|waste|radiation protection|"
    r"fuel elements|mining|safety|maintenance|literature|bibliogr|\banimals?\b|blood|tissue|patient|\brats?\b|\bmice\b|"
    r"trauma|clinical|reprocessing|pilot plant|criticality|accountability", re.I)
_OFF_TITLE = re.compile(
    r"\b(?:memo|progress|quarterly|annual|monthly|semiannual|summary report|interim report|status|proceedings|conference|"
    r"symposium|bibliography|reviews?|survey|lectures?|minutes|trip report|production test|unsolved problems|handbook|"
    r"programs?|failures?|incident|hazards?|heater|lessons)\b", re.I)
_SKY = re.compile(
    r"\b(?:astro\w*|stars?|stellar|supernova\w*|galax\w+|galactic|nebula\w*|cosmic|solar|sun|lunar|moon|planet\w*|"
    r"meteor\w*|comet\w*|quasars?|pulsars?|ionospher\w+|auror\w+|magnetospher\w+|van allen)\b", re.I)

_MARK = re.compile(r"[$/{]\s*(sup|sub)\s+([^$/}]{1,14})[$/}]", re.I)
_TAG = re.compile(r"<(sup|sub)>([^<]{1,14})</\1>", re.I)
_GREEK = re.compile(r"[$/{](alpha|beta|gamma|delta|epsilon|eta|theta|lambda|mu|nu|pi|rho|sigma|tau|phi|chi|psi|omega|kappa|zeta|xi)"
                    r"[$/}]", re.I)
_SUP = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_SUB = str.maketrans("0123456789+-", "₀₁₂₃₄₅₆₇₈₉₊₋")
_NAMES = {n.upper(): n for n in (
    "Auger", "Balmer", "Bragg", "Cerenkov", "Compton", "Coulomb", "Doppler", "Faraday", "Fermi", "Hall", "Josephson", "Lyman",
    "MeV", "keV", "eV", "GeV", "BeV", "Mössbauer", "Raman", "Rayleigh", "Stark", "Van", "Allen", "Zeeman", "DC", "AC", "RF",
    "UHF", "VHF", "NMR", "EPR", "II", "III", "IV", "VI", "VII", "Earth", "Jupiter", "Venus", "Mars")}


def plain_marks(text: str) -> str:
    """The archive's typing marks as plain text: "Ru$sup 10$$sup 3$" -> "Ru¹⁰³"."""
    def one(m: re.Match[str]) -> str:
        body = m.group(2).strip()
        table = _SUP if m.group(1).lower() == "sup" else _SUB
        moved = body.translate(table)
        return moved if not re.search(r"[\x21-\x7e]", moved) else ("^" if table is _SUP else "_") + body

    text = _TAG.sub(lambda m: f"${m.group(1)} {m.group(2)}$", text or "")
    text = _GREEK.sub(lambda m: m.group(1).lower(), text)
    text = _MARK.sub(one, text)
    text = re.sub(r"^\s*(?:[A-Z]?BS>|ABS>)\s*", "", text)
    return clean_text(re.sub(r"\s*\((?:auth|author|tr-auth|from [A-Z][\w. -]{2,30})\.?\)\s*\.?\s*$", "", text))


def plain_title(title: str) -> str:
    """Titles typed in capitals, in normal case. Symbols such as "RaE" keep their own case."""
    t = plain_marks(title).rstrip(" .")
    letters = [c for c in t if c.isalpha() and c.isascii()]
    if letters and sum(c.isupper() for c in letters) > 0.6 * len(letters):
        t = re.sub(r"[A-Za-z]+", lambda m: _NAMES.get(m.group(0).upper())
                   or (m.group(0).lower() if m.group(0).isupper() and (len(m.group(0)) > 2 or m.group(0) in _SMALL)
                       else m.group(0)), t)
        t = t[:1].upper() + t[1:]
    return clean_text(t, 200)


_SMALL = {"A", "AN", "AS", "AT", "BY", "IN", "IS", "IT", "NO", "OF", "ON", "OR", "TO", "UP", "WE"}


def stuck_sentence(text: str) -> str:
    """The sentence in which the report says something went unexplained ("" if none)."""
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text):
        if _STUCK.search(s) and not _SETTLED_HERE.search(s):
            return clean_text(s, 400)
    return ""


def strange_sentence(text: str) -> str:
    """The sentence that names the strange thing that was seen ("" if none)."""
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text):
        if _STRANGE.search(s) and not _SETTLED_HERE.search(s):
            return clean_text(s, 400)
    return ""


def judge(title: str, text: str, subjects: list[str]) -> tuple[bool, str]:
    """Is this worth hunting: something seen, in the report's own words, that nobody could explain?

    The sky and the earth pass on any wording of "we cannot explain it". A lab report passes only when a
    specific thing was seen and left unidentified, and it is not about fitting numbers to a model."""
    stuck = stuck_sentence(text)
    if not stuck:
        return False, "the report does not say that anything went unexplained"
    if _OFF_TITLE.search(title):
        return False, "a progress report, review or plant paper, not one finding"
    if _OFF_SUBJECT.search(title + " ; " + " ; ".join(subjects)):
        return False, "about running a plant, people or paperwork, not about nature"
    if len(text) < 150:
        return False, "too little text to judge it by"
    strange = strange_sentence(text)
    if _DULL.search(title):
        return False, "a routine laboratory measurement, not a mystery"
    if strange:
        return True, "an old report that saw something it could not explain"
    if not about_the_sky(title, subjects, stuck) and not _NATURE.search(f"{title} {stuck}"):
        return False, "a model or number that did not fit, not a strange thing somebody saw"
    if _THEORY_TITLE.search(title) or _WEAK.search(stuck):
        return False, "theory, or only a passing doubt, not a strange thing somebody saw"
    return True, "an old report that says it could not explain what it saw"


def about_the_sky(title: str, subjects: list[str], sentence: str) -> bool:
    return bool(_SKY.search(f"{title} {' '.join(subjects)} {sentence}"))


def record(row: Any, source: str, sky: bool | None = None) -> RawRecord | None:
    """One archive row as a record, or None if it is not a loose end.

    ``sky``: True keeps only reports about the sky, False only the others, None both."""
    if not isinstance(row, dict) or not str(row.get("osti_id") or "").isdigit():
        return None
    title, text = plain_title(str(row.get("title") or "")), plain_marks(str(row.get("description") or ""))
    subjects = [clean_text(s, 80) for s in row.get("subjects") or [] if s]
    year = re.match(r"(19[4-7]\d)\b", str(row.get("publication_date") or ""))
    if not title or not year or not judge(title, text, subjects)[0]:
        return None
    if sky is not None and about_the_sky(title, subjects, stuck_sentence(text)) != sky:
        return None
    osti_id = str(row["osti_id"])
    extra = {
        "origin_source": ORIGIN,
        "osti_id": osti_id,
        "open_text": stuck_sentence(text),
        "published_in": clean_text(row.get("journal_name"), 120),
        "kind": clean_text(row.get("product_type"), 40),
        "report_number": clean_text(row.get("report_number"), 60),
        "laboratory": clean_text(next(iter(row.get("research_orgs") or []), ""), 120),
        "subjects": subjects[:12],
    }
    return RawRecord(
        source=source, source_id=f"{ORIGIN}:{osti_id}", title=title, year=int(year.group(1)),
        link=f"https://{OSTI_HOST}/biblio/{osti_id}", excerpt=scrub_contacts(clean_text(text, EXCERPT_CHARS)),
        category=CATEGORY,
        extra=scrub_contacts({k: v for k, v in extra.items() if v not in (None, "", [])}))


def gap() -> float:
    return float(os.environ.get("ARCHIVED_OSTI_MIN_INTERVAL", "2"))


def fetch(http: _Polite, source: str, limit: int, state: dict[str, Any], today: date,
          sky: bool | None = None) -> tuple[list[RawRecord], str]:
    """Up to ``limit`` new loose ends. ``state`` (changed in place) remembers the page we are on.

    Returns (records, error). On an error the place is kept, so the next run goes on from there."""
    out: list[RawRecord] = []
    seen = set(state.get("seen", []))
    if state.get("finished_on"):
        if (today - date.fromisoformat(state["finished_on"])).days < REFRESH_DAYS:
            return out, ""
        state.update(window=0, page=1, finished_on="")
    error = ""
    try:
        while len(out) < limit:
            window, page = int(state.get("window", 0)), int(state.get("page", 1))
            if window >= len(WINDOWS):
                state["finished_on"] = today.isoformat()
                break
            start, end = WINDOWS[window]
            r = http.get(OSTI_HOST, OSTI_API, params={
                "q": QUERY, "publication_date_start": start, "publication_date_end": end,
                "sort": "publication_date asc", "rows": str(PAGE_ROWS), "page": str(page)})
            try:
                rows = r.json()
            except ValueError as e:
                raise _Unreachable(f"{OSTI_HOST}: response was not JSON") from e
            if not isinstance(rows, list):
                raise _Unreachable(f"{OSTI_HOST}: unexpected response")
            for row in rows:
                rec = record(row, source, sky)
                if rec is None or rec.source_id in seen:
                    continue
                if len(out) >= limit:
                    break  # the rest of this page waits for the next run
                seen.add(rec.source_id)
                out.append(rec)
            else:
                last = len(rows) < PAGE_ROWS
                state.update(window=window + last, page=1 if last else page + 1)
    except _Unreachable as e:
        error = str(e)
    state["seen"] = sorted(seen)
    return out, error
