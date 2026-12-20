"""What finishing a project takes: just a laptop, things to build or places to go, or a real lab.

Read from the topic and the first test the scorer already wrote. It is a rule, not a score: it costs
nothing, changes no score, and can be wrong on a record whose text says little. It asks what the win
takes, not the first step: most shelved drugs start with a desk search, but only a lab can show that
one works.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

NEEDS = ("laptop", "hands-on", "lab")

# The start of a step: "Set up ...", "..., then film ...", "... and log ...".
_STEP = r"(?:^|[.,;:]\s+|\b(?:then|and|or|to)\s+)(?:then\s+|and\s+)?"

# Equipment and materials nobody has at home.
_LAB = re.compile(
    r"\b(?:UHV|ultra-?high vacuum|vacuum chamber|controlled chamber|ICP-?MS|mass spectromet\w+|kelvin probe|"
    r"low-background detector|dna barcoding|microscope the|under a microscope|behaviou?ral assay|model animals|"
    r"superconducting (?:strip|sample|film)|beam ?time|cryostat|glass spherule|in vitro|in vivo|cell lines?|"
    r"request (?:split )?samples|re-measurement)\b|"
    r"\b(?:on|with|of) an? (?:[\w()-]+ ){0,3}crystals?\b|"
    + _STEP + r"(?:synthesi[sz]e|irradiate|anneal|heat-treat|contact two)\b", re.I)

# Going somewhere, or putting real things on a table.
_HANDS = re.compile(
    _STEP + r"(?:set up|deploy|place (?:an?|the|two|three|four|several|some|[\w-]+s)\b|install|mount|film|photograph|shake|freeze|plate|"
    r"record (?!of|from|that|for\b)|log (?!in|on|of)|collect (?:fresh |red-)?(?:\w+ ){0,5}samples?|"
    r"build (?:an? )?(?:[\w-]+ ){0,2}(?:rig|prototype|scale model|setup|cell|detector|tank)|"
    r"run an? (?:[\w-]+ ){0,2}(?:camera|tube|low-cost)|repeat the (?:\w+ ){0,2}(?:headlight|bench)|"
    r"(?:do|run) a timed camera)\b|"
    r"\b(?:night photography|time-lapse camera|multi-site|field mill|camera (?:log|survey)s?|"
    r"bench setup|high-speed camera|monitor logging)\b", re.I)

# A language whose next step is people or objects, not texts.
_PLACES = re.compile(r"\b(?:microscop\w*|museum-held|community consent|speakers? (?:alive|today)|fieldwork|field recordings?)\b", re.I)

_TELESCOPE = re.compile(r"\b(?:observing time|telescope time|schedule (?:[\w-]+ ){0,3}observations?)\b", re.I)

# A disease whose cause could show up in data anyone can download.
_OPEN_DATA = re.compile(
    r"\b(?:gwas|genom\w+|genetic|gene|transcriptom\w+|expression|sequenc\w+|variants?|gnomad|clinvar|"
    r"datasets?|summary statistics|metagenom\w+|proteom\w+|surveillance data)\b", re.I)


def needs(row: Mapping[str, Any]) -> str:
    """'laptop', 'hands-on' or 'lab' for one scored record."""
    source, category = row.get("source"), row.get("category")
    test = str(row.get("first_test") or "")
    if source == "patents":
        return "hands-on"  # the win is a working build
    if source == "medicine":
        if category == "old outbreak":
            return "laptop"
        open_data = _OPEN_DATA.search(test) and not test.startswith("None") and not _LAB.search(test)
        return "laptop" if open_data and category != "shelved drug" else "lab"
    if source == "physics":
        return "lab" if _LAB.search(test) else "hands-on" if _HANDS.search(test) else "laptop"
    if source == "languages":
        return "hands-on" if _PLACES.search(test) else "laptop"
    if source == "astronomy":
        return "hands-on" if _TELESCOPE.search(test) else "laptop"
    if source == "prizes":
        return "lab" if re.search(r"\b(?:therap\w+|healthspan|clinical)\b", str(row.get("title") or ""), re.I) else "laptop"
    return "laptop"  # math and ciphers: paper, code, scans
