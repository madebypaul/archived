"""Medical: major diseases without a reliable cure, illnesses nobody has explained, old outbreaks,
and drugs dropped in development. The stored key is ``medicine``; people see "medical".

Desk research on published data only. Nothing here is medical advice, and the scoring guidance
gives no credit to anything that would need testing on people.
"""

from __future__ import annotations

import re

from archived.sources.wikitopics import PICKED, WikiTopicSource

_OUTBREAK = re.compile(r"\b(?:epidemics?|outbreaks?|plagues?|pandemics?|health disasters)\b", re.I)


class MedicineSource(WikiTopicSource):
    name = "medicine"
    categories = ("unknown cause", "cancer", "brain", "infection", "immune system", "other disease",
                  "old outbreak", "biology", "shelved drug")
    topics = (
        ("Ailments of unknown cause", "unknown cause"),
        ("Idiopathic diseases", "unknown cause"),
        ("Syndromes of unknown causes", "unknown cause"),
        ("Unsolved problems in neuroscience", "brain"),
        ("Unsolved problems in biology", "biology"),
        ("Abandoned drugs", "shelved drug"),
    )
    # Titles exactly as Wikipedia spells them: a redirect has no text of its own and is dropped.
    picks = (
        ("unknown cause", ("Myalgic encephalomyelitis/chronic fatigue syndrome", "Long COVID")),
        ("cancer", (
            "Pancreatic cancer", "Glioblastoma", "Diffuse midline glioma", "Small-cell carcinoma", "Lung cancer",
            "Mesothelioma", "Breast cancer", "Triple-negative breast cancer", "Ovarian cancer", "Cholangiocarcinoma",
            "Hepatocellular carcinoma", "Esophageal cancer", "Stomach cancer", "Colorectal cancer", "Prostate cancer",
            "Bladder cancer", "Gallbladder cancer", "Anaplastic thyroid cancer", "Adrenocortical carcinoma",
            "Acute myeloid leukemia", "Multiple myeloma", "Melanoma", "Neuroblastoma", "Osteosarcoma", "Ewing sarcoma",
            "Leiomyosarcoma", "Angiosarcoma", "Cancer of unknown primary origin", "Metastasis", "Cachexia",
        )),
        ("brain", (
            "ALS", "Huntington's disease", "Frontotemporal dementia", "Lewy body dementia", "Creutzfeldt\u2013Jakob disease",
            "Progressive supranuclear palsy", "Multiple system atrophy", "Schizophrenia", "Bipolar disorder",
            "Major depressive disorder", "Epilepsy", "Migraine", "Stroke", "Traumatic brain injury", "Spinal cord injury",
            "Tinnitus",
        )),
        ("infection", (
            "HIV/AIDS", "Malaria", "Tuberculosis", "Antimicrobial resistance", "Sepsis", "Hepatitis B", "Dengue fever",
            "Chagas disease", "African trypanosomiasis", "Buruli ulcer",
        )),
        ("immune system", (
            "Type 1 diabetes", "Lupus", "Rheumatoid arthritis", "Crohn's disease", "Ulcerative colitis",
            "Systemic scleroderma",
        )),
        ("other disease", (
            "Endometriosis", "Polyendocrine metabolic ovarian syndrome", "Pre-eclampsia", "Preterm birth", "SIDS",
            "Cystic fibrosis", "Duchenne muscular dystrophy", "Sickle cell disease", "Idiopathic pulmonary fibrosis",
            "Heart failure", "Chronic kidney disease", "Osteoarthritis", "Macular degeneration", "Retinitis pigmentosa",
            "Glaucoma",
        )),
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
        if base == "unknown cause" and not found_via.startswith(PICKED) and (
                _OUTBREAK.search(title) or any(_OUTBREAK.search(c) for c in cats)):
            return "old outbreak"
        return base


SOURCE = MedicineSource()
