"""The model service behind the "api" and "cli" scorers, named in this one file only.

Nothing else in the code knows which service it is: to use another one, change the
values here (and the request shapes in scorers.py if it speaks a different protocol).
"""

from __future__ import annotations

from typing import Any

COMMAND = "claude"  # the command-line tool the "cli" scorer runs
DEFAULT_MODEL = "claude-haiku-5-5"  # the small, cheap model: all indexing runs on it
KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")  # either one turns on the "api" scorer
COMMAND_VARS = ("ARCHIVED_CLI_BIN", "ARCHIVED_CLAUDE_BIN")  # path to COMMAND; the second is the old name
PACKAGE = "anthropic"
# Oldest SDK known to accept output_config (structured outputs, effort) and the beta
# `fallbacks` parameter scorers.py sends. Older ones reject them with a TypeError.
MIN_SDK = "2.23.0"
# Names ARCHIVED_SCORER used to take, so an existing .env keeps working.
OLD_NAMES = {"claude": "cli", "claude-cli": "cli", "claude_cli": "cli", "anthropic": "api"}


def sdk() -> Any:
    """The SDK module (ModuleNotFoundError when it is not installed)."""
    import anthropic

    return anthropic


def new_client(**options: Any) -> Any:
    return sdk().Anthropic(**options)


def batch_request(custom_id: str, params: dict[str, Any]) -> Any:
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    return Request(custom_id=custom_id, params=MessageCreateParamsNonStreaming(**params))
