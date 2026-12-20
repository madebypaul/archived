"""Scorer backends, selected by ARCHIVED_SCORER: anthropic | claude-cli | ollama | none.

Every LLM backend exposes one method, `complete_json(system, user, schema)`, that
returns a ModelReply whose `data` is the parsed JSON object (or raw text that
validate.parse_json_object can parse). The caller validates and clamps it; a
backend never writes to the database.

Errors:
- ScorerUnavailable: the backend cannot run at all (no key, no binary, server
  down). The stage stops.
- Refused: the model declined (stop_reason "refusal"). The record is skipped,
  not retried on the same model.
- ScorerError: this one call failed (bad output, timeout, 5xx). Retried once.

ARCHIVED_SCORER unset = auto: anthropic if ANTHROPIC_API_KEY is set, else
claude-cli if `claude` is on PATH or in ~/.local/bin (where its installer puts it),
else none (code-only scorecards).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from archived import config
from archived.models import RawRecord

log = logging.getLogger("archived.pipeline")

DEFAULT_SCORE_MODEL = "claude-haiku-5-5"
DEFAULT_VERIFY_MODEL = "claude-haiku-5-5"  # indexing runs on Haiku only
DEFAULT_OLLAMA_MODEL = "llama3.1:8b"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
BACKENDS = ("anthropic", "claude-cli", "ollama", "none")
# Oldest anthropic SDK known to accept output_config (structured outputs, effort) and the
# beta `fallbacks` parameter this module sends. Older SDKs reject them with a TypeError.
MIN_ANTHROPIC_SDK = "2.23.0"
# claude-cli verify: one `claude -p` agent session per record. Each turn is one model
# request and counts as one call against --max-calls (AnthropicVerifier.max_steps = 5).
DEFAULT_VERIFY_MAX_TURNS = 5
MIN_VERIFY_TURNS = 2  # at least one search and the final answer
DEFAULT_VERIFY_MAX_USD = 1.0  # per-record spend cap passed to `claude -p --max-budget-usd`

# Server-side refusal fallback (server-side, beta). "default" lets the API pick the
# recommended fallback model per refusal category. Rejected by the Batches API.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEB_SEARCH_TOOL = {"type": "web_search_20260318", "name": "web_search", "max_uses": 5}


class ScorerError(RuntimeError):
    """One call failed; the caller may retry once."""


class Refused(ScorerError):
    """The model declined (stop_reason == "refusal")."""

    def __init__(self, message: str, category: str | None = None):
        super().__init__(message)
        self.category = category


class ScorerUnavailable(RuntimeError):
    """The backend cannot run at all (missing key, binary or server)."""


@dataclass
class ModelReply:
    data: Any  # parsed JSON object, or raw text holding one
    model: str
    meta: dict[str, Any] = field(default_factory=dict)


def _env(name: str, default: str | None = None) -> str | None:
    return config.env(name, default)


def score_model() -> str:
    return _env("ARCHIVED_SCORE_MODEL", DEFAULT_SCORE_MODEL) or DEFAULT_SCORE_MODEL


def verify_model() -> str:
    return _env("ARCHIVED_VERIFY_MODEL", DEFAULT_VERIFY_MODEL) or DEFAULT_VERIFY_MODEL


# ============================================================================ helpers


def _as_dict(block: Any) -> dict:
    if isinstance(block, dict):
        return block
    for attr in ("to_dict", "model_dump"):
        fn = getattr(block, attr, None)
        if callable(fn):
            try:
                d = fn()
                if isinstance(d, dict):
                    return d
            except Exception:  # pragma: no cover - defensive
                pass
    try:
        return dict(vars(block))
    except TypeError:
        return {}


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _collect_urls(value: Any, out: list[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "url" and isinstance(v, str):
                if v not in out:
                    out.append(v)
            else:
                _collect_urls(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _collect_urls(v, out)
    elif hasattr(value, "__dict__") and not isinstance(value, (str, bytes)):
        _collect_urls(_as_dict(value), out)


def found_urls_from_content(content: Any) -> list[str]:
    """URLs the API itself returned: web search/fetch results and text citations."""
    urls: list[str] = []
    for block in content or []:
        d = _as_dict(block)
        btype = d.get("type")
        if btype in ("web_search_tool_result", "web_fetch_tool_result"):
            _collect_urls(d.get("content"), urls)
        elif btype == "text":
            _collect_urls(d.get("citations") or [], urls)
    return urls


def _text_of(content: Any) -> str | None:
    for block in content or []:
        if _get(block, "type") == "text":
            return _get(block, "text")
    return None


def _refusal(resp: Any) -> Refused:
    details = _get(resp, "stop_details")
    category = _get(details, "category") if details is not None else None
    return Refused(f"model declined (category: {category or 'unspecified'})", category)


# ============================================================================ anthropic


class AnthropicBackend:
    """Official SDK. Scoring: structured outputs (output_config.format, strict JSON schema)."""

    name = "anthropic"
    stage = "llm"

    def __init__(self, model: str | None = None, client: Any = None, effort: str | None = None,
                 max_tokens: int = 4096):
        self.model = model or score_model()
        self.effort = effort or _env("ARCHIVED_SCORE_EFFORT", "low") or "low"
        self.max_tokens = max_tokens
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ModuleNotFoundError as exc:  # pragma: no cover - declared dependency
                raise ScorerUnavailable("the anthropic package is not installed: pip install anthropic") from exc
            try:
                self._client = anthropic.Anthropic()
            except Exception as exc:
                raise ScorerUnavailable(
                    "could not create the Anthropic client. Set ANTHROPIC_API_KEY in .env "
                    f"(or run `ant auth login`), or pick another ARCHIVED_SCORER. ({exc})") from exc
        return self._client

    def request_params(self, system: str, user: str, schema: dict) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        }

    def complete_json(self, system: str, user: str, schema: dict) -> ModelReply:
        params = self.request_params(system, user, schema)
        resp = _anthropic_call(lambda: self.client.messages.create(**params))
        return self.parse_message(resp)

    def parse_message(self, resp: Any) -> ModelReply:
        stop = _get(resp, "stop_reason")
        if stop == "refusal":
            raise _refusal(resp)
        if stop == "max_tokens":
            raise ScorerError("output cut off at max_tokens")
        text = _text_of(_get(resp, "content"))
        if text is None:
            raise ScorerError(f"no text block in the reply (stop_reason {stop!r})")
        usage = _get(resp, "usage")
        meta = {"stop_reason": stop}
        if usage is not None:
            meta["usage"] = {k: _get(usage, k) for k in ("input_tokens", "output_tokens",
                                                          "cache_read_input_tokens") if _get(usage, k) is not None}
        return ModelReply(data=text, model=_get(resp, "model") or self.model, meta=meta)

    # ---------------------------------------------------------------- Message Batches

    def batch_submit(self, items: list[tuple[str, str, str, dict]]) -> str:
        """items: (custom_id, system, user, schema). Returns the batch id."""
        from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
        from anthropic.types.messages.batch_create_params import Request

        requests = [Request(custom_id=cid, params=MessageCreateParamsNonStreaming(**self.request_params(s, u, sc)))
                    for cid, s, u, sc in items]
        batch = _anthropic_call(lambda: self.client.messages.batches.create(requests=requests))
        return batch.id

    def batch_ended(self, batch_id: str) -> bool:
        batch = _anthropic_call(lambda: self.client.messages.batches.retrieve(batch_id))
        return _get(batch, "processing_status") == "ended"

    def batch_results(self, batch_id: str) -> dict[str, ModelReply | Exception]:
        out: dict[str, ModelReply | Exception] = {}
        for item in _anthropic_call(lambda: list(self.client.messages.batches.results(batch_id))):
            cid = _get(item, "custom_id")
            result = _get(item, "result")
            rtype = _get(result, "type")
            if rtype == "succeeded":
                try:
                    out[cid] = self.parse_message(_get(result, "message"))
                except ScorerError as exc:
                    out[cid] = exc
            else:
                out[cid] = ScorerError(f"batch request {rtype}")
        return out


def _anthropic_call(fn: Callable[[], Any]) -> Any:
    """Map SDK exceptions onto the pipeline's error types."""
    try:
        import anthropic
    except ModuleNotFoundError as exc:  # pragma: no cover
        raise ScorerUnavailable("the anthropic package is not installed: pip install anthropic") from exc
    try:
        return fn()
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        raise ScorerUnavailable(
            "Anthropic API rejected the credentials. Set ANTHROPIC_API_KEY in .env (or run "
            f"`ant auth login`), or pick another ARCHIVED_SCORER. ({exc.__class__.__name__})") from exc
    except anthropic.NotFoundError as exc:
        raise ScorerUnavailable(f"model or endpoint not found: check ARCHIVED_SCORE_MODEL / "
                                f"ARCHIVED_VERIFY_MODEL ({exc.__class__.__name__})") from exc
    except anthropic.APIConnectionError as exc:
        raise ScorerError(f"network error talking to the Anthropic API ({exc.__class__.__name__})") from exc
    except anthropic.APIStatusError as exc:
        raise ScorerError(f"Anthropic API error {exc.status_code}") from exc
    except anthropic.APIError as exc:
        raise ScorerError(f"Anthropic API error ({exc.__class__.__name__})") from exc
    except TypeError as exc:  # the SDK raises TypeError when it finds no credentials at all
        if "authentication" in str(exc).lower():
            raise ScorerUnavailable(
                "no Anthropic credentials: set ANTHROPIC_API_KEY in .env (or run `ant auth login`), "
                "or pick another ARCHIVED_SCORER") from exc
        if "unexpected keyword argument" in str(exc):  # an SDK older than this module needs
            version = getattr(anthropic, "__version__", "unknown")
            raise ScorerUnavailable(
                f"the installed anthropic SDK ({version}) is too old for this request "
                f"({' '.join(str(exc).split())[:160]}). Upgrade it: pip install -U "
                f"'anthropic>={MIN_ANTHROPIC_SDK}'") from exc
        raise


# ============================================================================ claude CLI


# Where Claude Code's own installer puts the CLI. On Windows this folder may not be on
# PATH, so `claude` can be installed and logged in and still not be found there.
CLAUDE_INSTALL_DIR = os.path.join(os.path.expanduser("~"), ".local", "bin")


def claude_bin() -> str | None:
    """ARCHIVED_CLAUDE_BIN, else `claude` on PATH, else the installer's folder."""
    return _env("ARCHIVED_CLAUDE_BIN") or shutil.which("claude") or _installed_claude()


def _installed_claude() -> str | None:
    path = os.path.join(CLAUDE_INSTALL_DIR, "claude.exe" if os.name == "nt" else "claude")
    return path if os.path.isfile(path) else None


class ClaudeCliBackend:
    """Shells out to `claude -p --model <model> --output-format json` (the user's subscription).

    The rubric replaces Claude Code's system prompt, every tool is turned off, the
    session is not saved, and the record goes in on stdin (so text that starts with
    "-" can never be read as a flag). Output is validated strictly by the caller.
    """

    name = "claude-cli"
    stage = "llm"

    def __init__(self, model: str | None = None, binary: str | None = None,
                 runner: Callable[..., Any] = subprocess.run, effort: str | None = None,
                 timeout: float = 300.0):
        self.model = model or score_model()
        self.binary = binary or claude_bin()
        self.runner = runner
        self.effort = effort or _env("ARCHIVED_SCORE_EFFORT", "low") or "low"
        self.timeout = timeout

    def command(self, system: str, schema: dict, *, model: str | None = None, tools: str = "",
                output_format: str = "json", effort: str | None = None, max_turns: int | None = None,
                max_budget_usd: float | None = None) -> list[str]:
        if not self.binary:
            raise ScorerUnavailable("the `claude` CLI is not on PATH or in ~/.local/bin. Install Claude Code, set "
                                    "ARCHIVED_CLAUDE_BIN, or pick another ARCHIVED_SCORER.")
        cmd = [self.binary, "-p", "--model", model or self.model, "--output-format", output_format,
               "--json-schema", json.dumps(schema, separators=(",", ":")),
               "--system-prompt", system, "--tools", tools, "--no-session-persistence",
               "--strict-mcp-config", "--disable-slash-commands", "--effort", effort or self.effort]
        if tools:
            cmd += ["--allowedTools", tools, "--permission-mode", "dontAsk"]
        if max_turns is not None:
            cmd += ["--max-turns", str(int(max_turns))]
        if max_budget_usd is not None:
            cmd += ["--max-budget-usd", f"{float(max_budget_usd):.2f}"]
        if output_format == "stream-json":
            cmd.append("--verbose")
        return cmd

    def _run(self, cmd: list[str], user: str) -> str:
        try:
            proc = self.runner(cmd, input=user, capture_output=True, text=True, timeout=self.timeout,
                               cwd=tempfile.gettempdir())
        except FileNotFoundError as exc:
            raise ScorerUnavailable(f"cannot run {cmd[0]!r}: not found. Install Claude Code or set "
                                    "ARCHIVED_CLAUDE_BIN.") from exc
        except subprocess.TimeoutExpired as exc:
            raise ScorerError(f"claude -p timed out after {self.timeout:.0f}s") from exc
        if proc.returncode != 0:
            err = " ".join(str(proc.stderr or proc.stdout or "").split())[:300]
            raise ScorerError(f"claude -p exited {proc.returncode}: {err}")
        return proc.stdout or ""

    @staticmethod
    def _from_result(obj: dict) -> Any:
        if obj.get("is_error") or obj.get("subtype") not in (None, "success"):
            msg = " ".join(str(obj.get("result") or obj.get("subtype") or "error").split())[:300]
            raise ScorerError(f"claude -p reported an error: {msg}")
        structured = obj.get("structured_output")
        if isinstance(structured, dict):
            return structured
        result = obj.get("result")
        if isinstance(result, (dict, str)):
            return result
        raise ScorerError("claude -p returned no result")

    def complete_json(self, system: str, user: str, schema: dict) -> ModelReply:
        out = self._run(self.command(system, schema), user)
        try:
            obj = json.loads(out)
        except ValueError as exc:
            raise ScorerError("claude -p did not print JSON") from exc
        if not isinstance(obj, dict):
            raise ScorerError("claude -p printed an unexpected JSON value")
        meta = {k: obj[k] for k in ("total_cost_usd", "duration_ms", "num_turns") if k in obj}
        return ModelReply(data=self._from_result(obj), model=self.model, meta=meta)

    def verify_json(self, system: str, user: str, schema: dict, model: str, *, max_turns: int | None = None,
                    max_budget_usd: float | None = None) -> tuple[Any, list[str], dict]:
        """One `claude -p` agent run with WebSearch only. Returns (data, urls_seen_in_results, meta).

        max_turns / max_budget_usd bound the session (`--max-turns`, `--max-budget-usd`)."""
        cmd = self.command(system, schema, model=model, tools="WebSearch", output_format="stream-json",
                           effort=_env("ARCHIVED_VERIFY_EFFORT", "medium") or "medium",
                           max_turns=max_turns, max_budget_usd=max_budget_usd)
        out = self._run(cmd, user)
        urls: list[str] = []
        final: dict | None = None
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "user":
                for block in (_get(ev.get("message") or {}, "content") or []):
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        for u in re.findall(r"https?://[^\s<>\"'`)\]}]+", json.dumps(block.get("content"))):
                            u = u.rstrip(".,;\\")
                            if u not in urls:
                                urls.append(u)
            elif ev.get("type") == "result":
                final = ev
        if final is None:
            raise ScorerError("claude -p produced no result event")
        meta = {k: final[k] for k in ("total_cost_usd", "duration_ms", "num_turns") if k in final}
        return self._from_result(final), urls, meta


# ============================================================================ ollama


def ollama_url() -> str | None:
    return _env("OLLAMA_URL")


def ollama_model() -> str:
    return _env("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL) or DEFAULT_OLLAMA_MODEL


class OllamaBackend:
    """Local model: POST {OLLAMA_URL}/api/chat with `format` = the JSON schema."""

    name = "ollama"
    stage = "llm"

    def __init__(self, url: str | None = None, model: str | None = None, http: Any = None,
                 timeout: float = 180.0):
        self.url = (url or ollama_url() or DEFAULT_OLLAMA_URL).rstrip("/")
        self.ollama_model = model or ollama_model()
        self.model = f"ollama/{self.ollama_model}"
        self.timeout = timeout
        self._http = http

    @property
    def http(self) -> Any:
        if self._http is None:
            import httpx

            self._http = httpx.Client(timeout=self.timeout, headers={"User-Agent": config.USER_AGENT})
        return self._http

    def available(self) -> bool:
        try:
            r = self.http.get(f"{self.url}/api/tags", timeout=3.0)
            return 200 <= r.status_code < 300
        except Exception:
            return False

    def complete_json(self, system: str, user: str, schema: dict) -> ModelReply:
        import httpx

        body = {
            "model": self.ollama_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "format": schema,
            "stream": False,
        }
        try:
            r = self.http.post(f"{self.url}/api/chat", json=body, timeout=self.timeout)
        except httpx.ConnectError as exc:
            raise ScorerUnavailable(f"Ollama is not answering at {self.url} (set OLLAMA_URL, run "
                                    "`ollama serve`)") from exc
        except httpx.HTTPError as exc:
            raise ScorerError(f"Ollama request failed ({exc.__class__.__name__})") from exc
        if r.status_code == 404:
            raise ScorerUnavailable(f"Ollama has no model {self.ollama_model!r}: run "
                                    f"`ollama pull {self.ollama_model}` or set OLLAMA_MODEL")
        if r.status_code >= 400:
            raise ScorerError(f"Ollama returned HTTP {r.status_code}")
        try:
            content = r.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ScorerError("Ollama reply has no message content") from exc
        return ModelReply(data=content, model=self.model)


# ============================================================================ none (code only)


def _prize_payout(prize_usd: Any) -> int | None:
    try:
        v = float(prize_usd)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    # $100 -> 20, $1k -> 40, $10k -> 60, $100k -> 80, $1M+ -> 95
    return int(max(10, min(95, round(20 * math.log10(v) - 20))))


def _known_bool(v: Any) -> bool | None:
    """True / False for a real signal, None for unknown (spec: None is never False)."""
    if v is None or (isinstance(v, str) and v.strip().lower() in ("", "unknown", "none", "null")):
        return None
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1")
    return bool(v)


def _known_int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if math.isfinite(f) and f >= 0 else None


def code_scorecard(rec: RawRecord, signals: dict[str, Any], default_payoff: str = "build") -> dict[str, Any]:
    """A conservative scorecard from code signals only (stage "code").

    A None (or missing) signal means unknown: it moves no score and its reason says
    "unknown", never false or 0. A prize stated in another currency counts as a
    documented prize (no exchange rate is invented: payout is a mid score).

    market (can one person build and sell something from it?) needs a model's read of the
    record: code only knows whether an old patent has expired. Everything else gets a
    conservative middle value whose reason says "unknown". The summary is always "" (code
    never writes one; displays fall back to the excerpt)."""
    s = signals or {}
    reasons: dict[str, str] = {}
    payout = _prize_payout(s.get("prize_usd"))
    amount, currency = _known_int(s.get("prize_amount")), s.get("prize_currency")
    if payout is not None:
        reasons["payout"] = "from code signal prize_usd (log scale)"
    elif amount and isinstance(currency, str) and currency.strip() and currency.strip().upper() != "USD":
        payout = 50
        reasons["payout"] = (f"documented prize of {amount:,} {currency.strip().upper()[:8]}; not converted "
                             "to USD (no exchange rate in code), so a mid score")
    else:
        payout, reasons["payout"] = 15, "no documented prize in the code signals"
    expired = _known_bool(s.get("patent_expired")) if rec.source == "patents" else None
    if expired is True:
        market = 40
        reasons["market"] = ("patent_expired=True: the old patent no longer blocks building and selling "
                             "it; buyer, cost to make and competitors unknown (not assessed without a model)")
    else:
        market = 30
        reasons["market"] = "unknown: not assessed without a model (conservative middle default)"
    has_wiki = _known_bool(s.get("has_wikipedia"))
    repos = _known_int(s.get("github_repos"))
    wiki_crowd = {True: 25, False: 0, None: 10}[has_wiki]
    crowded = 30 + wiki_crowd + (min(40, repos * 4) if repos is not None else 0)
    out = {
        "solvable_now": 30, "proof": 30, "payout": payout, "market": market,
        "achievable": 30,  # conservative default, like solvable_now (a model's read replaces it)
        "ownable": 30 if rec.source == "patents" else 20,
        "recognition": {True: 50, False: 25, None: 35}[has_wiki],
        "impact": 25,
        "crowded": min(100, crowded),
        "cost_usd": None, "difficulty": "hard",
        "payoff": default_payoff,
        "why_it_died": "UNKNOWN",
        "what_changed": "not assessed (code-only scorecard)",
        "why_line": "code-only estimate; score with an AI backend for a real read",
        "first_test": "", "physics_risk": "not assessed",
        "obvious_combination": False,
        "summary": "",
    }

    def shown(v: Any) -> str:
        return "unknown" if v is None else str(v)

    reasons.update({
        "solvable_now": "default: not assessed without a model",
        "achievable": "default: not assessed without a model",
        "proof": "default: not assessed without a model",
        "ownable": "default by source",
        "recognition": {True: "has_wikipedia", False: "no Wikipedia article (has_wikipedia=False)",
                        None: "Wikipedia unknown (no has_wikipedia signal): middle default"}[has_wiki],
        "impact": "default: not assessed without a model",
        "crowded": f"has_wikipedia={shown(has_wiki)}, github_repos={shown(repos)}"
                   + (" (unknown signals add little)" if has_wiki is None or repos is None else ""),
        "difficulty": "conservative default",
    })
    out["reasons"] = reasons
    return out


# ============================================================================ selection


def scorer_name() -> str:
    raw = (_env("ARCHIVED_SCORER", "auto") or "auto").strip().lower()
    if raw in ("", "auto"):
        if _env("ANTHROPIC_API_KEY") or _env("ANTHROPIC_AUTH_TOKEN"):
            return "anthropic"
        if claude_bin():
            return "claude-cli"
        return "none"
    aliases = {"claude": "claude-cli", "cli": "claude-cli", "claude_cli": "claude-cli", "api": "anthropic",
               "code": "none", "off": "none"}
    raw = aliases.get(raw, raw)
    if raw not in BACKENDS:
        raise ValueError(f"ARCHIVED_SCORER={raw!r} is not one of {', '.join(BACKENDS)} (or auto)")
    return raw


def get_scorer(name: str | None = None) -> Any:
    """The configured scorer backend, or None for the code-only scorer."""
    name = name or scorer_name()
    if name == "anthropic":
        return AnthropicBackend()
    if name == "claude-cli":
        return ClaudeCliBackend()
    if name == "ollama":
        return OllamaBackend()
    return None


def get_junk_checker() -> OllamaBackend | None:
    """Stage-1 checker: only when OLLAMA_URL is set and answers."""
    if not ollama_url():
        return None
    backend = OllamaBackend()
    return backend if backend.available() else None


# ============================================================================ verify (anthropic)


class AnthropicVerifier:
    """The verify model + web search + strict submit tool, with the server-side refusal fallback."""

    name = "anthropic"
    max_steps = 5  # requests per record: pause_turn resumes + one nudge

    def __init__(self, model: str | None = None, client: Any = None, effort: str | None = None,
                 max_tokens: int = 16000):
        self.model = model or verify_model()
        self.effort = effort or _env("ARCHIVED_VERIFY_EFFORT", "medium") or "medium"
        self.max_tokens = max_tokens
        self._backend = AnthropicBackend(model=self.model, client=client)

    def verify(self, system: str, user: str, tool: dict, take_call: Callable[[], bool]) -> tuple[Any, list[str], dict]:
        """Returns (tool input, urls actually returned by the API, meta). take_call() reserves budget."""
        client = self._backend.client
        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        tools = [dict(WEB_SEARCH_TOOL), tool]
        urls: list[str] = []
        nudged = False
        meta: dict[str, Any] = {"requests": 0}
        for _ in range(self.max_steps):
            if not take_call():
                raise BudgetExhausted("max-calls reached during verify")
            meta["requests"] += 1
            resp = _anthropic_call(lambda: client.beta.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                tools=tools,
                messages=messages,
                output_config={"effort": self.effort},
            ))
            content = list(_get(resp, "content") or [])
            for u in found_urls_from_content(content):
                if u not in urls:
                    urls.append(u)
            served = _get(resp, "model") or self.model
            meta["model"] = served
            if any(_get(b, "type") == "fallback" for b in content):
                meta["fallback"] = True
            stop = _get(resp, "stop_reason")
            if stop == "refusal":
                raise _refusal(resp)
            for b in content:
                if _get(b, "type") == "tool_use" and _get(b, "name") == tool["name"]:
                    return _get(b, "input"), urls, meta
            messages.append({"role": "assistant", "content": content})
            if stop == "pause_turn":
                continue  # server-side tool loop paused: send it back unchanged to resume
            if nudged:
                break
            nudged = True
            messages.append({"role": "user", "content": f"Now call {tool['name']} with your findings."})
        raise ScorerError("verify: the model never submitted a verification")


def _env_number(name: str, default: float, lo: float) -> float:
    raw = _env(name)
    try:
        v = float(raw) if raw not in (None, "") else default
    except ValueError:
        log.warning("%s=%r is not a number; using %s", name, raw, default)
        v = default
    return max(lo, v) if math.isfinite(v) else default


class CliVerifier:
    """`claude -p` with WebSearch. A session is many model turns, so every turn is charged:
    the turn cap is reserved from the budget up front (`--max-turns`), and the turns the
    session did not use are given back afterwards from its reported num_turns."""

    name = "claude-cli"

    def __init__(self, model: str | None = None, backend: ClaudeCliBackend | None = None,
                 max_turns: int | None = None, max_budget_usd: float | None = None):
        self.model = model or verify_model()
        self.backend = backend or ClaudeCliBackend(model=self.model)
        self.max_turns = int(max_turns if max_turns is not None else
                             _env_number("ARCHIVED_VERIFY_MAX_TURNS", DEFAULT_VERIFY_MAX_TURNS, MIN_VERIFY_TURNS))
        self.max_budget_usd = (max_budget_usd if max_budget_usd is not None else
                               _env_number("ARCHIVED_VERIFY_MAX_USD", DEFAULT_VERIFY_MAX_USD, 0.01))

    def verify(self, system: str, user: str, tool: dict, take_call: Callable[..., bool]) -> tuple[Any, list[str], dict]:
        """take_call(n) reserves n calls (a pipeline Budget; its refund() returns unused turns)."""
        remaining = getattr(take_call, "remaining", None)
        turns = self.max_turns if remaining is None else min(self.max_turns, int(remaining))
        if turns < MIN_VERIFY_TURNS or not take_call(turns):
            raise BudgetExhausted(f"max-calls reached during verify (a claude -p verify needs "
                                  f"{MIN_VERIFY_TURNS}-{self.max_turns} calls, one per turn)")
        data, urls, meta = self.backend.verify_json(system, user, tool["input_schema"], self.model,
                                                    max_turns=turns, max_budget_usd=self.max_budget_usd)
        used = meta.get("num_turns")
        if isinstance(used, int) and not isinstance(used, bool) and used >= 1:
            refund = getattr(take_call, "refund", None)
            if used < turns and callable(refund):
                refund(turns - used)
            elif used > turns and not take_call(used - turns):  # cannot happen with --max-turns
                log.warning("claude -p used %d turns, %d reserved; budget is full", used, turns)
        meta["turns_reserved"] = turns
        meta["model"] = self.model
        return data, urls, meta


class BudgetExhausted(RuntimeError):
    pass


def get_verifier(name: str | None = None) -> Any:
    name = name or scorer_name()
    if name == "anthropic":
        return AnthropicVerifier()
    if name == "claude-cli":
        return CliVerifier()
    return None


def wait_for_batch(backend: AnthropicBackend, batch_id: str, max_wait_s: float, poll_s: float = 30.0,
                   sleep: Callable[[float], None] = time.sleep) -> bool:
    """Poll a batch until it ends or max_wait_s passes. True if it ended."""
    deadline = time.monotonic() + max_wait_s
    while True:
        if backend.batch_ended(batch_id):
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(max(0.05, min(poll_s, deadline - time.monotonic())))


__all__ = [
    "AnthropicBackend", "AnthropicVerifier", "BACKENDS", "BudgetExhausted", "ClaudeCliBackend",
    "CliVerifier", "ModelReply", "OllamaBackend", "Refused", "ScorerError", "ScorerUnavailable",
    "code_scorecard", "found_urls_from_content", "get_junk_checker", "get_scorer", "get_verifier",
    "scorer_name", "score_model", "verify_model", "wait_for_batch",
]
