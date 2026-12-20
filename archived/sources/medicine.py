"""Medicine: illnesses nobody has explained, old outbreaks, and drugs dropped in development.

Desk research on published data only. Nothing here is medical advice, and the scoring guidance
gives no credit to anything that would need testing on people.
"""

from __future__ import annotations

import re

from archived.sources.wikitopics import WikiTopicSource

_OUTBREAK = re.compile(r"\b(?:epidemics?|outbreaks?|plagues?|pandemics?|health disasters)\b", re.I)


class MedicineSource(WikiTopicSource):
    name = "medicine"
    categories = ("unknown cause", "old outbreak", "brain", "biology", "shelved drug")
    topics = (
        ("Ailments of unknown cause", "unknown cause"),
        ("Idiopathic diseases", "unknown cause"),
        ("Syndromes of unknown causes", "unknown cause"),
        ("Unsolved problems in neuroscience", "brain"),
        ("Unsolved problems in biology", "biology"),
        ("Abandoned drugs", "shelved drug"),
    )
    guidance = (
        "Source: medicine (illnesses of unknown cause, historical outbreaks, drugs dropped in development).",
        "Only desk research on published or open data counts: records, genomes, trial registries, literature. Anything that "
        "needs patients, self-testing, or making or taking a substance is not achievable for one person: score it very low.",
        "proof: agreement with independent records or open data, or a testable prediction a lab could check. Never a cure claim.",
        "solvable_now: modern enablers are ancient DNA results, digitized records, open trial and gene databases, "
        "structure prediction and literature mining.",
        "achievable for a shelved drug: finding a documented, checkable case for another use; not developing the drug.",
        "payout: only a documented prize counts. recognition: a published paper. crowded: common diseases are very crowded.",
    )

    def category_for(self, found_via: str, title: str, cats: list[str]) -> str | None:
        base = super().category_for(found_via, title, cats)
        if base == "unknown cause" and (_OUTBREAK.search(title) or any(_OUTBREAK.search(c) for c in cats)):
            return "old outbreak"
        return base


SOURCE = MedicineSource()
