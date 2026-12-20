"""Stage 0 helpers: the global physics gate and the "borderline" test for stage 1.

The physics gate drops records whose own text claims something conservation of
energy or momentum rules out (perpetual motion, over-unity, free-energy machines,
reactionless drives...). It is free, deterministic and applies to every source.

It only matches specific phrases, because single words are legitimate science:
"free energy" alone is ordinary thermodynamics (Gibbs/Helmholtz), a heat pump has
a COP above 1, and a "perpetual calendar" is fine.
"""

from __future__ import annotations

import re

from archived.models import RawRecord

# Thermodynamics words that make a "free energy" mention legitimate (Gibbs energy,
# osmotic / salinity-gradient power...).
_THERMO = (r"\b(?:gibbs|helmholtz|enthalpy|entropy|thermodynamic\w*|chemical\s+potential|of\s+mixing|"
           r"osmotic|salinity|concentration\s+gradient)\b")
# Heat pumps and refrigerators legitimately move more heat than the work they use.
_HEAT_PUMP = r"\b(?:heat[\s-]+pumps?|coefficient\s+of\s+performance|cop\b|refrigerat\w*|ambient\s+heat)"

# (label, pattern, unless). Matched case-insensitively against title + excerpt; a rule
# with an `unless` pattern does not fire when that pattern also appears in the text.
_HARD = [
    ("perpetual motion", r"\bperpetu(?:al|um)[\s-]+(?:motion|mobile|power|engine|motor)\b", None),
    ("perpetual motion", r"\bperpetuum\s+mobile\b", None),
    ("over-unity", r"\bover[\s-]?unity\b", None),
    ("free-energy machine",
     r"\bfree[\s-]+energy\s+(?:device|machine|generator|motor|engine|apparatus|source|plant)s?\b", None),
    ("free-energy machine", r"\b(?:generat|produc|creat|extract)\w*\s+free[\s-]+energy\b", _THERMO),
    ("self-running machine",
     r"\bself[\s-]+(?:running|sustaining|perpetuating)\s+(?:motor|generator|engine|dynamo)s?\b", None),
    ("zero-point energy device",
     r"\bzero[\s-]+point\s+energy\s+(?:device|generator|machine|motor|extraction|extractor|converter)s?\b", None),
    ("energy from nothing", r"\b(?:energy|power|electricity)\s+(?:out\s+)?of\s+nothing\b", None),
    ("energy from nothing", r"\b(?:energy|power|electricity)\s+from\s+nothing\b", None),
    ("more out than in",
     r"\bmore\s+(?:energy|power|work)\s+(?:out\s+)?than\s+(?:it\s+)?(?:is\s+|was\s+)?"
     r"(?:put\s+in|supplied|consumed|consumes|input|used|uses|takes|required|requires)\b", _HEAT_PUMP),
    ("reactionless drive", r"\breactionless\s+(?:drive|thruster|propulsion|engine)\b", None),
    ("overbalanced wheel", r"\bover[\s-]?balanced\s+wheels?\b", None),
    ("water as fuel", r"\bwater[\s-]+(?:fuel|fueled|fuelled)\s+(?:car|engine|vehicle|cell|motor)s?\b", None),
    ("water as fuel", r"\bwater[\s-]+powered\s+(?:car|automobile)s?\b", None),
    ("water as fuel",
     r"\b(?:car|automobile|vehicle)s?\s+(?:that\s+|which\s+)?runs?\s+on\s+(?:plain\s+|ordinary\s+)?water\b", None),
]

# Weaker phrases: not dropped by code, but sent to the stage-1 junk check (if any)
# and flagged to the scorer as physics_red_flags.
_SOFT = [
    ("magnetic motor claim", r"\b(?:magnet|magnetic)\s+(?:motor|engine)\s+(?:that|which)\s+runs?\b"),
    ("self-powered claim", r"\bself[\s-]+powered\s+(?:motor|generator|engine)\b"),
    ("gravity motor", r"\bgravity[\s-]+(?:motor|engine)s?\b"),
    ("perpetual", r"\bperpetual(?:ly)?\b"),
    ("free energy", r"\bfree[\s-]+energy\b"),
    ("antigravity", r"\banti[\s-]?gravity\b"),
    ("zero-point", r"\bzero[\s-]+point\s+energy\b"),
    ("cold fusion", r"\bcold\s+fusion\b"),
]

_HARD_RE = [(label, re.compile(p, re.IGNORECASE), re.compile(u, re.IGNORECASE) if u else None)
            for label, p, u in _HARD]
_SOFT_RE = [(label, re.compile(p, re.IGNORECASE)) for label, p in _SOFT]
_THERMO_RE = re.compile(_THERMO, re.IGNORECASE)

# Excerpts shorter than this are too thin for the scorer to judge on their own.
THIN_EXCERPT_CHARS = 40


def _text(rec: RawRecord) -> str:
    return f"{rec.title or ''}\n{rec.excerpt or ''}"


def physics_gate(rec: RawRecord) -> tuple[bool, str]:
    """Return (keep, reason). keep=False means the record's own text claims impossible physics."""
    text = _text(rec)
    for label, rx, unless in _HARD_RE:
        m = rx.search(text)
        if m and not (unless is not None and unless.search(text)):
            return False, f"physics gate: {label} ({m.group(0).strip()!r})"
    return True, "physics gate: ok"


def soft_physics_flags(rec: RawRecord) -> list[str]:
    """Labels of weaker physics red flags (empty list = none)."""
    text = _text(rec)
    flags = []
    for label, rx in _SOFT_RE:
        if rx.search(text):
            if label == "free energy" and _THERMO_RE.search(text):
                continue
            if label == "perpetual" and not re.search(r"\bperpetual(?:ly)?\s+(?:motion|power|running|moving|rotat\w*)",
                                                       text, re.IGNORECASE):
                continue
            if label not in flags:
                flags.append(label)
    return flags


def is_borderline(rec: RawRecord, keep_reason: str = "") -> tuple[bool, str]:
    """Should a record that passed stage 0 get the optional stage-1 junk check?

    Borderline = the source's prefilter said so ("borderline..." / "maybe..."),
    the excerpt is too thin to judge, or a soft physics red flag is present.
    """
    reason = (keep_reason or "").strip().lower()
    if reason.startswith(("borderline", "maybe", "unsure", "weak")):
        return True, f"prefilter: {keep_reason.strip()}"
    flags = soft_physics_flags(rec)
    if flags:
        return True, "soft physics flags: " + ", ".join(flags)
    if len((rec.excerpt or "").strip()) < THIN_EXCERPT_CHARS:
        return True, "thin excerpt"
    return False, ""
