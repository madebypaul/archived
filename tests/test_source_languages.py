"""Lost languages: what counts as one, and how old it is. Made-up pages only, no network."""

from __future__ import annotations

from pathlib import Path

import pytest

from archived.models import SOURCES, RawRecord
from archived.sources import get_source
from archived.sources import languages as L

SEED = Path(__file__).resolve().parents[1] / "archived" / "sources" / "data" / "languages_seed.json"


def page(title, text, category=L.LANGUAGE, cats=()):
    return RawRecord(source="languages", source_id="enwiki:1", title=title, year=None, category=category,
                     link="https://en.wikipedia.org/wiki/X", excerpt=text, extra={"wiki_categories": list(cats)})


def test_the_topic_is_registered_and_its_seed_passes():
    src = get_source("languages")
    assert src.name == "languages" and "languages" in SOURCES
    seed = src.import_file(SEED)
    assert seed and all(src.prefilter(r)[0] for r in seed)
    assert {r.category for r in seed} <= {L.SCRIPT, L.INSCRIPTION, L.EARLY, L.LANGUAGE}


@pytest.mark.parametrize("title, text, kept", [
    ("Fooish language", "Fooish is an extinct language of the valley. Its family is unknown.", True),
    ("Fooan", "Fooan is an extinct unclassified language of the coast.", True),
    ("Fooish language", "Fooish is an endangered language with 40 speakers.", False),
    ("Fooish languages", "The Fooish languages are an extinct family.", False),
    ("Foo people", "The Foo people were an extinct tribe. Their language is unknown.", False),
    ("Foocant", "Foocant is an extinct cryptolect, a secret language of thieves.", False),
    ("Unclassified language", "An unclassified language is a language whose family is not known. Some are extinct.", False),
])
def test_only_single_lost_languages_are_kept(title, text, kept):
    assert get_source("languages").prefilter(page(title, text))[0] is kept


@pytest.mark.parametrize("title, text, kept", [
    ("Foo script", "The Foo script is an undeciphered writing system used in palace records.", True),
    ("Foo Codex", "The Foo Codex is an illustrated book by an unknown author, in an unknown script.", True),
    ("Foo script", "The Foo script was deciphered in 1952.", False),
    ("Foo Hill", "Foo Hill is an archaeological site where a few signs were found.", False),
    ("Foo script", "The Foo script is a mythological writing system.", False),
    ("Decipherment of Foo", "Many people have tried to read the undeciphered Foo tablets.", False),
    ("Ideogram", "An ideogram is a symbol. Some undeciphered scripts use them.", False),
])
def test_only_writing_nobody_can_read_is_kept(title, text, kept):
    assert get_source("languages").prefilter(page(title, text, L.SCRIPT))[0] is kept


@pytest.mark.parametrize("text, cats, want", [
    ("A language.", ["Languages extinct in the 18th century"], (1700, True)),
    ("A language.", ["Languages extinct in the 3rd century BC"], (-300, True)),
    ("Signs. They were carved around 1800 BC. It was found in 1900.", [], (-1800, True)),
    ("Found in 1902.", [], (None, False)),  # the year it was dug up says nothing about its age
])
def test_the_year_is_the_age_of_the_language_not_of_the_find(text, cats, want):
    assert L._age(text, cats)[:2] == want
