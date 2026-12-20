"""The laptop / hands-on / lab rule: free, read from the topic and the first test."""
import pytest

from archived.needs import NEEDS, needs


@pytest.mark.parametrize("want, source, category, test", [
    ("laptop", "math", "number theory", "Set up a computer search for small cases."),
    ("laptop", "ciphers", None, "Transcribe the scan and try a homophonic solver."),
    ("hands-on", "patents", None, "Read the claims and check the dates."),  # the win is a working build
    ("laptop", "physics", None, "Re-analyse the public station logs against each candidate."),
    ("laptop", "physics", None, "Check whether reports cluster in time and place, using only open data."),
    ("hands-on", "physics", None, "Compile past reports, then set up two cheap cameras at the site."),
    ("hands-on", "physics", None, "Place two cheap microphones near the river."),
    ("lab", "physics", None, "Repeat the run on a fresh crystal in UHV."),
    ("lab", "physics", None, "Set up the cell, then irradiate it for a week."),  # a lab beats hands-on
    ("laptop", "medicine", "disease", "Mine open GWAS data for loci that replicate."),
    ("lab", "medicine", "disease", "None of the open datasets covers this."),
    ("lab", "medicine", "shelved drug", "Search open gene expression data for a new target."),
    ("laptop", "medicine", "old outbreak", "Read the parish registers."),
    ("hands-on", "languages", None, "Compare the wear on a few museum-held objects."),
    ("laptop", "languages", None, "Count sign order in the published corpus."),
    ("hands-on", "astronomy", None, "Schedule short follow-up observations of the field."),
    ("laptop", "astronomy", None, "Search the plate archive."),
])
def test_needs(want, source, category, test):
    got = needs({"source": source, "category": category, "title": "Fake", "first_test": test})
    assert got == want and got in NEEDS


def test_a_prize_for_a_therapy_needs_a_lab_and_a_bare_row_does_not_break():
    assert needs({"source": "prizes", "title": "Fake prize for therapies", "first_test": ""}) == "lab"
    assert needs({"source": "prizes", "title": "Fake prize for a proof", "first_test": None}) == "laptop"
    assert needs({}) in NEEDS
