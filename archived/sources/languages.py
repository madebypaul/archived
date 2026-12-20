"""Lost languages: scripts nobody can read, and extinct languages nobody can place.

Wikipedia (CC BY-SA 4.0), in this order:

1. The "Undeciphered writing systems" list page. It gives the date of each script.
2. Categories of undeciphered scripts, the inscriptions written in them, and early signs.
3. Categories of unclassified and unattested languages. Most of the world's unclassified languages
   are still spoken; a language stays only when the page says it is extinct, ancient or unrecorded.

``year`` is how old the writing is, or when the language was last spoken or first written down, as
the page says it. Years before the common era are negative.
"""

from __future__ import annotations

import re
from typing import Any

from ..models import RawRecord
from .ciphers import _Polite, parse_writing_systems, parse_year, year_from_categories
from .wikitopics import WikiTopicSource

SCRIPT, INSCRIPTION, EARLY, LANGUAGE = "script", "inscription", "early signs", "lost language"
LIST_PAGE = "Undeciphered writing systems"
LISTED = "listed:"  # queue marker of a page named by LIST_PAGE, followed by the year the list gives

_REGIONS = ("Africa", "Asia", "Europe", "North America", "South America")
_LOST_CAT = re.compile(r"\b(?:extinct|ancient|unattested|dead|undeciphered|medieval) ?(?:languages?|writing)?\b|^Languages extinct", re.I)
_LOST = re.compile(
    r"\b(?:extinct|unattested|undeciphered|ancient|formerly spoken|once spoken|was spoken|were spoken|"
    r"was an? [^.]{0,60}?language|no longer spoken|died out|dead language|last (?:known )?speakers?|"
    r"only (?:known|attested) (?:from|in|by|through)|pre-(?:Roman|Indo-European|Greek|Columbian))\b", re.I)
_ALIVE = re.compile(r"\b(?:is spoken|are spoken|spoken by (?:about |around |some |approximately )?[\d,]+|still spoken|"
                    r"(?:is|are) (?:an? )?(?:\w+ ){0,3}(?:endangered|moribund))\b", re.I)
_READ = re.compile(r"\b(?:was|were|has been|have been) (?:successfully |fully |finally |eventually |largely |first )*deciphered\b", re.I)
_UNREAD = re.compile(r"\bundeciphered\b|\bnot (?:yet |been |fully |convincingly )*deciphered\b|\bunread\b", re.I)
_UNREAD_BOOK = re.compile(r"\b(?:unknown|undeciphered|unread|unidentified)\b[^.]{0,60}\b(?:language|script|writing|alphabet)\b", re.I)
_NOT_A_TEXT = re.compile(r"\(Unicode block\)|\bdecipherment\b|\b(?:fonts?|keyboards?)\b", re.I)
# Pages that share a category with the real thing: a kind of writing, a region's scripts together, a
# working notation that people can still read.
_OVERVIEW = re.compile(
    r"^(?:(?:un)?(?:attested|classified) language|ideogram|pictogram|semasiography|proto-writing|quipu|wampum|warazan|veve|"
    r"siglas poveiras|dongba symbols|nsibidi|aztec script|aegean numerals|cypriot syllabary|hokkaido characters|"
    r"rapa nui calendar|pithos|(?:paleohispanic|iberian|khitan) scripts|.* writing systems|ancient inscriptions in .*)$", re.I)
_PLACE = re.compile(r"\b(?:is|was) (?:an? |the )(?:(?!(?:in|of|at|from|used|found|located) )[\w-]+ ){0,5}"
                    r"(?:site|settlement|town|palace|village|civili[sz]ation|culture)\b", re.I)
_A_LANGUAGE = re.compile(r"\b(?:language|substrat(?:e|um))\b(?! family)", re.I)
_SECRET = re.compile(r"\b(?:cryptolect|cant|secret language|jargon)\b", re.I)
_FAKE = re.compile(r"\b(?:hoax|forgery|mythological|fictional)\b", re.I)
_EXTINCT_CAT = re.compile(r"^Languages extinct in the (\d{1,2})(?:st|nd|rd|th) century(?: (BC)E?)?$")
_BCE = re.compile(r"\bBCE?\b")


class LanguagesSource(WikiTopicSource):
    name = "languages"
    categories = (SCRIPT, INSCRIPTION, EARLY, LANGUAGE)
    topics = (
        ("Undeciphered writing systems", SCRIPT),
        ("Inscriptions in undeciphered writing systems", INSCRIPTION),
        ("Inscriptions in unknown languages", INSCRIPTION),
        ("Linear A", INSCRIPTION),
        ("Rongorongo", INSCRIPTION),
        ("Proto-writing", EARLY),
        ("Tyrsenian languages", LANGUAGE),
        ("Pre-Indo-European languages", LANGUAGE),
        ("Unattested languages", LANGUAGE),
        ("Unclassified languages", LANGUAGE),
        *((f"Unclassified languages of {r}", LANGUAGE) for r in _REGIONS),
    )
    guidance = (
        "Source: lost languages (scripts nobody can read, and extinct languages nobody can place).",
        "solvable_now: modern enablers are digital corpora and sign lists, better imaging of worn surfaces, "
        "statistical and language-model comparison with known languages, and wordlists that are now searchable. "
        "A tiny corpus with no bilingual text has not become easier.",
        "proof: a reading is checkable only when it works on texts that were not used to build it. A language "
        "family is checkable when regular sound matches show up across a wordlist.",
        "payout: only a documented prize counts. ownable/recognition: naming credit for a published reading, not a patent.",
        "crowded: the famous scripts have had thousands of solvers; an obscure inscription or a short colonial "
        "wordlist has had very few.",
    )

    # ---- listing

    def _list_titles(self, http: _Polite) -> list[list[str]]:
        data = self._wiki(http, {"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                                 "titles": LIST_PAGE})
        out: list[list[str]] = []
        for page in data.get("query", {}).get("pages", []):
            for rev in (page.get("revisions") or [])[:1]:
                for e in parse_writing_systems(rev.get("slots", {}).get("main", {}).get("content", "")):
                    if not e["fragment"]:  # a pointer into a longer article is not a page of its own
                        out.append([e["target"], LISTED + ("" if e["year"] is None else str(e["year"]))])
        have = {t for t, _ in out}
        return out + [row for row in super()._list_titles(http) if row[0] not in have and row[0] != LIST_PAGE]

    def _details(self, http: _Polite, titles: list[str]) -> dict[str, dict[str, Any]]:
        """The list links some scripts by an older name, so redirects are followed to the real page."""
        pages = super()._details(http, titles)
        moved = [t for t in titles if (pages.get(t) or {}).get("redirect")]
        if moved:
            data = self._wiki(http, {"action": "query", "titles": "|".join(moved), "redirects": "1"})
            to = {r["from"]: r["to"] for r in data.get("query", {}).get("redirects", [])
                  if r.get("from") and r.get("to") and not r.get("tofragment")}
            if to:
                real = super()._details(http, sorted(set(to.values())))
                pages.update({t: real[goal] for t, goal in to.items() if goal in real})
        return pages

    # ---- one page

    def category_for(self, found_via: str, title: str, cats: list[str]) -> str | None:
        if found_via.startswith(LISTED):
            return SCRIPT
        kind = super().category_for(found_via, title, cats)
        if kind == INSCRIPTION and re.search(r"^(?:Linear A|Rongorongo)$|\b(?:script|syllabary|hieroglyphs)$", title, re.I):
            return SCRIPT
        return kind

    def _record(self, page: dict[str, Any] | None, found_via: str) -> RawRecord | None:
        rec = super()._record(page, found_via)
        if rec is None:
            return None
        x = rec.extra
        if found_via.startswith(LISTED):
            x["found_via"] = LIST_PAGE
            listed = found_via.removeprefix(LISTED)
            if listed:
                rec.year, x["year_approx"], x["year_text"] = int(listed), True, f"dated on the list page {LIST_PAGE!r}"
                return rec
        year, approx, words = _age(rec.excerpt or "", x.get("wiki_categories") or [])
        if year is not None:
            rec.year, x["year_approx"], x["year_text"] = year, approx, words
        return rec

    # ---- scoring hooks

    def prefilter(self, rec: RawRecord) -> tuple[bool, str]:
        keep, why = super().prefilter(rec)
        text, cats = rec.excerpt or "", (rec.extra or {}).get("wiki_categories") or []
        first = re.split(r"(?<=[a-z)][.])\s+(?=[A-Z])", text, maxsplit=1)[0]
        if not keep and "published work" in why and _UNREAD_BOOK.search(first):
            keep, why = True, "a book nobody can read"
        if not keep:
            return keep, why
        if _OVERVIEW.match(rec.title):
            return False, "a kind of writing or an overview, not one thing to read"
        if _FAKE.search(first):
            return False, "a legend or a likely fake"
        if _NOT_A_TEXT.search(rec.title):
            return False, "about the study of a script, not a text or a language"
        if rec.category == LANGUAGE:
            if re.search(r"\blanguages$", rec.title, re.I):
                return False, "a family or a region, not one lost language"
            if not _A_LANGUAGE.search(rec.title) and not re.search(r"\b(?:is|was) an? [^.]{0,80}?\blanguage\b", first, re.I):
                return False, "about a people or a place, not a language"
            if _SECRET.search(first):
                return False, "a secret slang, not a lost language"
            if _ALIVE.search(text):
                return False, "still spoken, so not a lost language"
            if not _LOST.search(text) and not any(_LOST_CAT.search(str(c)) for c in cats):
                return False, "the page does not say the language is extinct"
        elif _PLACE.search(first) and not _UNREAD.search(first):
            return False, "about a people or a place, not a text"
        elif _READ.search(text) and not _UNREAD.search(text):
            return False, "already deciphered"
        return keep, why


def _age(text: str, cats: list[str]) -> tuple[int | None, bool, str]:
    """(year, approximate, the words it came from): a dated category first, then the first sentence
    that dates the thing before the common era."""
    for c in cats:
        m = _EXTINCT_CAT.match(str(c))
        if m:
            n = int(m.group(1))
            return (-n * 100 if m.group(2) else max((n - 1) * 100, 1)), True, str(c)
    year, approx, words = year_from_categories([str(c) for c in cats])
    if year is not None and not _BCE.search(words):
        return year, approx, words
    for sentence in re.split(r"(?<=[.;])\s+(?=[A-Z])", text):
        if _BCE.search(sentence):
            year, approx = parse_year(sentence, plain_numbers=False)
            if year is not None:
                return year, approx, sentence[:160]
    return None, False, ""


SOURCE = LanguagesSource()
