"""Environment and paths. Everything private lives under the findings dir.

- `.env` is loaded once (python-dotenv), searching from the current directory up.
  Values already set in the real environment win over `.env`.
- The findings dir comes from ARCHIVED_FINDINGS_DIR (default ./findings, relative
  to the current directory) and is created on demand, never at import time.
"""

from __future__ import annotations

import os
from pathlib import Path

REMINDER = (
    "findings/ stays private until any provisional patent is filed. "
    "Old patents are public; your improvement is the secret."
)

DEFAULT_MAX_CALLS = 25
DEFAULT_PORT = 8787
DEFAULT_FINDINGS_DIR = "findings"
USER_AGENT = "archived/0.1 (personal research index)"

_env_loaded = False


def load_env(force: bool = False) -> None:
    """Load `.env` from the current directory (or a parent). Never overrides real env vars."""
    global _env_loaded
    if _env_loaded and not force:
        return
    _env_loaded = True
    try:
        from dotenv import find_dotenv, load_dotenv
    except ModuleNotFoundError:  # dotenv is a declared dependency; stay usable without it
        return
    path = find_dotenv(usecwd=True)
    if path:
        load_dotenv(path, override=False)


def env(name: str, default: str | None = None) -> str | None:
    """Read an env var after loading `.env`. Empty strings count as unset."""
    load_env()
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value


def findings_dir(create: bool = True) -> Path:
    """The private findings directory (ARCHIVED_FINDINGS_DIR, default ./findings)."""
    raw = env("ARCHIVED_FINDINGS_DIR", DEFAULT_FINDINGS_DIR) or DEFAULT_FINDINGS_DIR
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def findings_path(*parts: str, create_parent: bool = True) -> Path:
    """A path inside the findings dir; its parent directory is created on demand."""
    path = findings_dir(create=create_parent).joinpath(*parts)
    if create_parent:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return findings_path("archived.db")


def briefs_dir() -> Path:
    path = findings_dir() / "briefs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def starred_path() -> Path:
    return findings_path("starred.md")
