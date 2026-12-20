"""Source registry. Each source module registers one Source subclass."""

from __future__ import annotations

from importlib import import_module

from archived.models import SOURCES
from archived.sources.base import Source


def get_source(name: str) -> Source:
    if name not in SOURCES:
        raise ValueError(f"unknown source {name!r}; expected one of {SOURCES}")
    module = import_module(f"archived.sources.{name}")
    return module.SOURCE


def all_sources() -> list[Source]:
    out = []
    for name in SOURCES:
        try:
            out.append(get_source(name))
        except ModuleNotFoundError:
            continue
    return out
