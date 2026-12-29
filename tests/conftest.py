"""Pytest fixtures for CampAIgn-RPG-Engine tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_FIXTURES = Path(__file__).resolve().parent / "fixtures"
if str(_FIXTURES) not in sys.path:
    sys.path.insert(0, str(_FIXTURES))


@pytest.fixture(autouse=True, scope="session")
def _register_reference_handlers():
    from reference_handlers import register_reference_handlers

    register_reference_handlers()


@pytest.fixture(autouse=True, scope="session")
def _no_ai_memory_writer():
    """Affinity 3's memory writer never calls a real AI in tests (files nothing).

    Session-wide, so a background writer thread that outlives its test still
    gets the fake.
    """
    from campaign_rpg_engine.memory_modules.affinity_3 import writer

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer, "call_memory_writer", lambda prompt, *, turn_number=0: "{}")
        yield


@pytest.fixture(autouse=True, scope="session")
def _no_ai_line_reader():
    """Affinity 3's line reader never calls a real AI in tests (no line asks to recall)."""
    from campaign_rpg_engine.memory_modules.affinity_3 import line_reader

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(line_reader, "call_line_reader", lambda prompt, *, turn_number=0: "{}")
        yield


@pytest.fixture(autouse=True, scope="session")
def _no_real_embeddings():
    """Affinity 3's memory search never calls a real embedding model in tests
    (search stays off unless a test passes its own embedder)."""
    from campaign_rpg_engine.memory_modules.affinity_3 import vectors

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(vectors, "call_embedder", lambda texts: None)
        yield
