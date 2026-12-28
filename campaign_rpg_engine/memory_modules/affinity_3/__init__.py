"""Affinity 3 memory: notebook, graph and desk (registry id ``affinity_3``)."""

from __future__ import annotations

from campaign_rpg_engine.memory_modules.affinity_3.module import (
    AFFINITY3_DISPLAY_NAME,
    AFFINITY3_MODULE_ID,
    DEFAULT_DESK_BUDGET,
    Affinity3Module,
    validate_desk_budget,
)
from campaign_rpg_engine.memory_modules.affinity_3.notebook import Notebook, NotebookEntry

__all__ = [
    "AFFINITY3_DISPLAY_NAME",
    "AFFINITY3_MODULE_ID",
    "DEFAULT_DESK_BUDGET",
    "Affinity3Module",
    "Notebook",
    "NotebookEntry",
    "validate_desk_budget",
]
