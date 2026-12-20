"""Validate and clamp every model output before it can reach the database.

Model output is untrusted: numbers are clamped to range, enums are normalised or
rejected, text is reduced to one clean short line, and unknown keys are ignored.
Anything that cannot be repaired raises InvalidOutput (the caller retries once,
then skips the record).

URLs in model text are never trusted: the scorer has no web access, so every URL it
writes is removed; the verifier keeps only URLs its web searches actually returned.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from archived.models import (
    DIFFICULTY,
    NULLABLE_SCORE_FIELDS,
    PAYOFF,
    SCORE_FIELDS,
    WHY_DIED,
)
from archived.pipeline.prompts import PRIZE_REALITY, REASON_FIELDS, VERIFY_FIELDS

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
MAX_LINE = 300
MAX_WHY_LINE = 140
MAX_SUMMARY = 420  # the plain-English summary: 2-3 sentences (the prompt asks for at most 400)
MAX_COST_USD = 100_000_000


class InvalidOutput(ValueError):
    """Model output that cannot be turned into a valid scorecard."""


# Every URL: any scheme://, bare www. hosts (markdown renderers auto-link them), protocol-relative
# //host.tld links (a markdown image or link resolves them), and javascript:/vbscript:/data:/file: URLs.
# brief._TEXT_URL is the same pattern.
URL_PATTERN = (
    r"(?:[a-z][a-z0-9+.-]*://"  # any scheme:// (http, https, ftp, file, ...)
    r"|(?<![\w./@-])www\."  # bare www. hosts (markdown renderers auto-link them)
    r"|(?<![\w:/])//(?=[\w-]+(?:\.[\w-]+)+)"  # protocol-relative //host.tld (a markdown image can load it)
    r"|\b(?:javascript|vbscript):(?=\S)"  # script URLs
    r"|\bdata:(?=[\w.+-]+/[\w.+-]+[;,]|[;,])"  # data: URLs
    r"|\bfile:(?=/))"
    r"[^\s<>\"'`)\]]*"
)
_URL = re.compile(URL_PATTERN, re.IGNORECASE)
LINK_REMOVED = "[link removed]"


def strip_urls(text: str, keep: Any = ()) -> str:
    """Replace every URL in model text with LINK_REMOVED, except those in `keep`."""
    keep_n = {_norm_url(u) for u in keep if isinstance(u, str)}

    def repl(m: re.Match) -> str:
        whole = m.group(0)
        url = whole.rstrip(".,;:!?")
        if url and _norm_url(url) in keep_n:
            return whole
        return LINK_REMOVED + whole[len(url):]

    return _URL.sub(repl, text) if text else text


# Proper names the model often writes without their accent; the board's titles carry the accent.
# A small closed table (name as written -> name as shown). Not applied inside URLs or identifiers.
NAME_FIXES = {"Erdos": "Erdős"}
_NAME_FIX_RE = re.compile(r"(?<![\w/_=.#%~])(" + "|".join(map(re.escape, NAME_FIXES)) + r")(?![\w/_=#%~]|\.\w)")


def fix_names(text: str) -> str:
    """Apply NAME_FIXES to model text ("Erdos" -> "Erdős")."""
    return _NAME_FIX_RE.sub(lambda m: NAME_FIXES[m.group(1)], text) if text else text


def model_line(value: Any, max_len: int = MAX_LINE, keep: Any = ()) -> str:
    """One clean line of model text with unverified URLs removed and names normalised."""
    return clean_line(fix_names(strip_urls(clean_line(value, 4 * max_len), keep)), max_len)


def model_summary(value: Any, max_len: int = MAX_SUMMARY, keep: Any = ()) -> str:
    """The scorer's plain-English summary: one clean paragraph, unverified URLs removed.

    Too long: cut after the last full sentence that fits (when that keeps at least a third),
    else at max_len with an ellipsis. Missing or empty -> "" (displays fall back to the excerpt).
    """
    text = clean_line(fix_names(strip_urls(clean_line(value, 4 * max_len), keep)), 4 * max_len)
    if len(text) <= max_len:
        return text
    head = text[:max_len]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", head + " ")]
    cut = ends[-1] if ends else 0
    if cut >= max_len // 3:
        return head[:cut].rstrip()
    return clean_line(text, max_len)


def clean_line(value: Any, max_len: int = MAX_LINE) -> str:
    if value is None:
        return ""
    s = _CONTROL.sub(" ", str(value))
    s = " ".join(s.split())
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def parse_json_object(text: Any) -> dict:
    """Parse a JSON object from model text (tolerates ```json fences and leading prose)."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str) or not text.strip():
        raise InvalidOutput("empty model output")
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.DOTALL)
    if fence:
        s = fence.group(1)
    try:
        data = json.loads(s)
    except ValueError:
        start, end = s.find("{"), s.rfind("}")
        if start < 0 or end <= start:
            raise InvalidOutput("model output is not JSON") from None
        try:
            data = json.loads(s[start:end + 1])
        except ValueError as exc:
            raise InvalidOutput(f"model output is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise InvalidOutput("model output is not a JSON object")
    return data


def _number(name: str, value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise InvalidOutput(f"{name}: expected a number, got {value!r}")
    if isinstance(value, (int, float)):
        v = float(value)
    elif isinstance(value, str):
        m = re.fullmatch(r"\s*\$?\s*(-?[\d,]*\.?\d+)\s*(?:usd)?\s*", value, re.IGNORECASE)
        if not m:
            raise InvalidOutput(f"{name}: expected a number, got {value!r}")
        v = float(m.group(1).replace(",", ""))
    else:
        raise InvalidOutput(f"{name}: expected a number, got {type(value).__name__}")
    if not math.isfinite(v):
        raise InvalidOutput(f"{name}: not finite")
    return v


def clamp_score(name: str, value: Any) -> int:
    return max(0, min(100, int(round(_number(name, value)))))


def _cost(value: Any) -> int | None:
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "null", "none", "unknown", "n/a")):
        return None
    return max(0, min(MAX_COST_USD, int(round(_number("cost_usd", value)))))


_PAYOFF_ALIASES = {
    "patent?": "patent?", "patent": "patent?", "patentable": "patent?",
    "prize": "prize", "bounty": "prize",
    "name it": "name it", "name_it": "name it", "nameit": "name it", "name-it": "name it",
    "build": "build", "build it": "build",
    "sell": "sell", "sell it": "sell", "make and sell": "sell", "make it and sell it": "sell",
    "build and sell": "sell",
}


def choice(name: str, value: Any, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str):
        raise InvalidOutput(f"{name}: expected one of {allowed}, got {value!r}")
    v = value.strip()
    if v in allowed:
        return v
    if name == "payoff":
        mapped = _PAYOFF_ALIASES.get(v.lower())
        if mapped:
            return mapped
    elif name == "why_it_died":
        up = re.sub(r"[\s-]+", "_", v.upper())
        if up in allowed:
            return up
    else:
        low = v.lower()
        if low in allowed:
            return low
    raise InvalidOutput(f"{name}: expected one of {allowed}, got {value!r}")


def _bool(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "1"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "no", "0", ""):
        return False
    if value is None:
        return False
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    raise InvalidOutput(f"{name}: expected true/false, got {value!r}")


def _reasons(raw: Any, required: tuple[str, ...], optional: tuple[str, ...] = (),
             keep_urls: Any = ()) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise InvalidOutput("reasons: expected an object with one line per field")
    out: dict[str, str] = {}
    missing = []
    for f in (*required, *optional):
        line = model_line(raw.get(f), keep=keep_urls)
        if line:
            out[f] = line
        elif f in required:
            missing.append(f)
    if missing:
        raise InvalidOutput(f"reasons: missing a reason for {', '.join(missing)}")
    return out


def validate_scorecard(raw: Any, *, legacy: bool = False) -> dict[str, Any]:
    """Turn raw model output into clean ScoreCard fields + reasons. Raises InvalidOutput.

    legacy=True is for output an OLDER prompt version asked for (a Message Batch submitted
    before an upgrade, already paid for): a sub-score that prompt did not have
    (models.NULLABLE_SCORE_FIELDS, i.e. market) may be missing or null and is then None
    (unknown), and its reason is optional. The summary is "" when missing, as always."""
    data = parse_json_object(raw)
    optional_scores = NULLABLE_SCORE_FIELDS if legacy else ()
    missing = [f for f in SCORE_FIELDS if f not in data and f not in optional_scores]
    if missing:
        raise InvalidOutput(f"missing fields: {', '.join(missing)}")
    out: dict[str, Any] = {
        f: None if f in optional_scores and data.get(f) is None else clamp_score(f, data[f]) for f in SCORE_FIELDS
    }
    out["cost_usd"] = _cost(data.get("cost_usd"))
    out["difficulty"] = choice("difficulty", data.get("difficulty"), DIFFICULTY)
    out["payoff"] = choice("payoff", data.get("payoff"), PAYOFF)
    out["why_it_died"] = choice("why_it_died", data.get("why_it_died"), WHY_DIED)
    out["what_changed"] = model_line(data.get("what_changed"))
    out["why_line"] = model_line(data.get("why_line"), MAX_WHY_LINE)
    if not out["why_line"]:
        raise InvalidOutput("why_line is empty")
    out["first_test"] = model_line(data.get("first_test"))
    out["physics_risk"] = model_line(data.get("physics_risk"))
    out["obvious_combination"] = _bool("obvious_combination", data.get("obvious_combination", False))
    out["summary"] = model_summary(data.get("summary"))
    required = tuple(f for f in SCORE_FIELDS if f not in optional_scores)
    optional = tuple(f for f in REASON_FIELDS if f not in required)
    out["reasons"] = _reasons(data.get("reasons"), required, optional)
    # Physics-limited ideas are not solvable now, whatever else the model said.
    if out["why_it_died"] == "PHYSICS_LIMITED":
        out["solvable_now"] = min(out["solvable_now"], 5)
        if out.get("achievable") is not None:
            out["achievable"] = min(out["achievable"], 5)
    return out


def validate_junk(raw: Any) -> tuple[bool, str]:
    data = parse_json_object(raw)
    if "junk" not in data:
        raise InvalidOutput("junk check: missing 'junk'")
    junk = _bool("junk", data["junk"])
    reason = model_line(data.get("reason"), 200)
    if junk and not reason:
        raise InvalidOutput("junk check: a junk verdict needs a reason")
    return junk, reason or "not junk"


def safe_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u.lower().startswith(("https://", "http://")) or len(u) > 2000:
        return None
    if any(c.isspace() for c in u) or _CONTROL.search(u) or any(c in u for c in "<>\"'`"):
        return None
    return u


def _norm_url(u: str) -> str:
    return u.rstrip("/").split("#", 1)[0].lower()


def validate_verify(raw: Any, found_urls: list[str] | tuple[str, ...] | set[str]) -> dict[str, Any]:
    """Clean verify output. Sources are kept only if a web search actually returned them."""
    data = parse_json_object(raw)
    missing = [f for f in (*VERIFY_FIELDS, "difficulty") if f not in data]
    if missing:
        raise InvalidOutput(f"verify: missing fields: {', '.join(missing)}")
    out: dict[str, Any] = {f: clamp_score(f, data[f]) for f in VERIFY_FIELDS}
    out["difficulty"] = choice("difficulty", data.get("difficulty"), DIFFICULTY)
    pr = data.get("prize_reality", "unclear")
    out["prize_reality"] = pr if pr in PRIZE_REALITY else "unclear"
    found = {_norm_url(u): u for u in (safe_url(x) for x in found_urls) if u}
    # Free text keeps only URLs the searches returned; anything else is removed.
    out["prior_art"] = model_line(data.get("prior_art"), keep=found.values())
    out["summary"] = model_line(data.get("summary"), keep=found.values())
    out["reasons"] = _reasons(data.get("reasons"), (*VERIFY_FIELDS, "difficulty"), keep_urls=found.values())
    kept: list[dict[str, str]] = []
    dropped = 0
    raw_sources = data.get("sources") or []
    if not isinstance(raw_sources, list):
        raw_sources = []
    for s in raw_sources[:30]:
        url = safe_url(s.get("url")) if isinstance(s, dict) else None
        if url and _norm_url(url) in found:
            if all(k["url"] != url for k in kept):
                kept.append({"url": url, "supports": model_line(s.get("supports"), 200, keep=found.values())})
        else:
            dropped += 1
    out["sources"] = kept
    out["unverified_sources_dropped"] = dropped
    return out
