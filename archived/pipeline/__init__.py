"""archived pipeline: find -> filter -> score -> verify. It ranks candidates; it never solves them.

Entry points (each returns a small summary dict; all share one --max-calls budget per run):

    run_find_more(conn, source, limit, max_calls)        fetch new records -> stages 0-2
    run_import(conn, source, path, max_calls)            local bulk file   -> stages 0-2
    run_score(conn, max_calls)                           records without a current card -> stage 2
    run_score_top(conn, top, options, filters, max_calls) re-score the top N rows that lack achievable
    run_verify(conn, top, options, filters, max_calls)   web-check the top N -> stage 3

Each also takes an optional keyword `progress=callable(summary_dict)` for live progress
(the server's background jobs use it).

Scorer backend: ARCHIVED_SCORER = anthropic | claude-cli | ollama | none (unset = auto:
anthropic if ANTHROPIC_API_KEY is set, else claude-cli if `claude` is on PATH or in
~/.local/bin, else none).

Environment (all optional):
    ARCHIVED_SCORE_MODEL     scoring model (default claude-haiku-5-5), effort ARCHIVED_SCORE_EFFORT (low)
    ARCHIVED_VERIFY_MODEL    verify model (default claude-haiku-5-5), effort ARCHIVED_VERIFY_EFFORT (medium)
    ARCHIVED_CLAUDE_BIN      path to the `claude` CLI (default: found on PATH or in ~/.local/bin)
    OLLAMA_URL, OLLAMA_MODEL local Ollama (stage-1 junk check whenever it answers; scorer if chosen)
    ARCHIVED_BATCH           auto (default) | off: Message Batches for >100 records in one anthropic pass
    ARCHIVED_BATCH_MAX_WAIT  seconds to wait for a batch before leaving it pending (default 3600);
                             `archived score` collects pending batches without new calls
"""

from archived.pipeline.gate import is_borderline, physics_gate, soft_physics_flags
from archived.pipeline.prompts import ACCEPTED_PROMPT_VERSIONS, CODE_VERSION, PROMPT_VERSION, VERIFY_VERSION
from archived.pipeline.stages import run_find_more, run_import, run_score, run_score_top, run_verify

__all__ = [
    "ACCEPTED_PROMPT_VERSIONS", "CODE_VERSION", "PROMPT_VERSION", "VERIFY_VERSION", "is_borderline", "physics_gate",
    "run_find_more", "run_import", "run_score", "run_score_top", "run_verify", "soft_physics_flags",
]
