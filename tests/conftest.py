"""Shared fixtures."""

from __future__ import annotations

import pytest

from archived.pipeline import scorers


@pytest.fixture(autouse=True)
def no_installed_claude(tmp_path, monkeypatch):
    """Tests must never find (and pay for) the real `claude` in the user's ~/.local/bin."""
    monkeypatch.setattr(scorers, "CLAUDE_INSTALL_DIR", str(tmp_path / "no-claude-here"))
