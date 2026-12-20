"""archived pipeline: find -> filter -> score -> verify. It ranks candidates; it never solves them.

Entry points (each returns a small summary dict; all share one --max-calls budget per run):

    run_find_more(conn, source, limit, max_calls)        fetch new records -> stages 0-2
    run_import(conn, source, path, max_calls)            local bulk file   -> stages 0-2
    run_score(conn, max_calls)                           records without a current card -> stage 2
    run_score_top(conn, top, options, filters, max_calls) re-score the top N rows that lack achievable
    run_verify(conn, top, options, filters, max_calls)   web-check the top N -> stage 3

Each also takes an optional keyword `progress=callable(summary_dict)` for live progress
(the server's background jobs use it).

Scorer backend: ARCHIVED_SCORER = api | cli | ollama | none (unset = auto: api if an API key
is set, else cli if its command is on PATH or in ~/.local/bin, else none). provider.py names
the service, the command, the key variables and the default model.

Environment (all optional):
    ARCHIVED_SCORE_MODEL     scoring model (default: the cheapest one), effort ARCHIVED_SCORE_EFFORT (low)
    ARCHIVED_VERIFY_MODEL    verify model (default: the cheapest one), effort ARCHIVED_VERIFY_EFFORT (medium)
    ARCHIVED_CLI_BIN         path to the scorer command (default: found on PATH or in ~/.local/bin)
    OLLAMA_URL, OLLAMA_MODEL local Ollama (stage-1 junk check whenever it answers; scorer if chosen)
    ARCHIVED_BATCH           auto (default) | off: Message Batches for >100 records in one api pass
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
