"""
Prompt block model and renderer (V0.4.1b; fixed system/user layout in 2.0).

Sessions assemble LLM prompts from ``slot``, ``plugin_slot`` and ``section``
blocks. Since 2.0 the block *order* is fixed and split into two chat messages:

* system (same for every turn; generic world text first so agents share a
  cached prefix, then per-agent text): grid / world rules, compound turn
  rules, move range, JSON output format, lorebook constant entries, room,
  character;
* user (changes every turn): lorebook keyword-triggered entries, memory,
  enabled plugin slots, passive vision.

Section text and slot options stay editable. Saved layouts with a custom
order (or old ``text`` / ``lorebook`` blocks) still load: their order is
ignored and they are mapped onto the fixed layout (see
:func:`canonicalize_prompt_blocks`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

from campaign_rpg_engine.coordinate_mode import (
    COORDINATE_MODE_RELATIVE,
    normalize_coordinate_mode,
)
from campaign_rpg_engine.llm.prompt_context import (
    PromptContext,
    _compound_turn_rules,
    apply_turn_verb_availability,
    compound_output_format,
    compound_output_format_relative,
    compound_turn_rules_relative,
    render_character_slot,
    render_grid_description_slot,
    render_look_and_interact_slot,
    render_move_instructions_slot,
    render_passive_vision_slot,
)


def _is_registered_plugin_slot(name: str) -> bool:
    from campaign_rpg_engine.prompt_slots.registry import is_prompt_slot_registered

    return is_prompt_slot_registered(name)


from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.llm.prompt_messages import SYSTEM_ROLE, USER_ROLE, PromptMessages
from campaign_rpg_engine.lorebook.matcher import (
    build_scan_corpus,
    render_lorebook,
    split_lorebook_entries,
)
from campaign_rpg_engine.lorebook.models import DEFAULT_LOREBOOK_CHAR_BUDGET, Lorebook
from campaign_rpg_engine.lorebook.scan_config import LorebookScanConfig
from campaign_rpg_engine.prompt_template import prompt_context_slots

BlockType = Literal["slot", "plugin_slot", "text", "section"]

EDITABLE_SECTION_NAMES = frozenset({"compound_rules", "output_format"})

SLOT_DESCRIPTIONS: dict[str, str] = {
    "character": "Agent name, personality, and detailed description",
    "passive_vision": "Passive vision, look hints, reachable and [far] object interactions",
    "memory": "Memory module render for the agent",
    "current_situation": "Short lines about the agent's present state, rebuilt every turn and never stored in memory (hidden when empty)",
    "area_description": "Narrative description of the current area",
    "grid_description": "Grid bounds and coordinate instructions",
    "compound_rules": "Compound turn rules (editable as a section block)",
    "rules": "Alias for compound_rules",
    "move_instructions": "Move targets and move_speed guidance",
    "look_and_interact": "Deprecated — merged into passive_vision (0.6.0c); renders empty",
    "lorebook": "Legacy (pre-2.0) per-book lorebook slot; ignored by the fixed layout",
    "lorebook_constant": "Constant entries from loaded lorebooks (system message; hidden when empty)",
    "lorebook_triggered": "Keyword-matched entries from loaded lorebooks (user message; hidden when empty)",
    "output_format": "JSON output shape (editable as a section block)",
}

KNOWN_SLOT_NAMES = frozenset(SLOT_DESCRIPTIONS)


def list_registered_plugin_slot_names() -> list[str]:
    from campaign_rpg_engine.prompt_slots.registry import list_registered_prompt_slots

    return [name for name in list_registered_prompt_slots() if name not in KNOWN_SLOT_NAMES]


SLOT_SETTINGS: dict[str, dict[str, Any]] = {
    "character": {
        "label": "Character",
        "fields": [
            {"key": "include_name", "label": "Name", "default": True},
            {"key": "include_personality", "label": "Personality", "default": True},
            {"key": "include_description", "label": "Description", "default": True},
        ],
        "min_enabled": 1,
    },
    "passive_vision": {
        "label": "Passive vision",
        "fields": [
            {"key": "include_you_are_at", "label": "You are at", "default": True},
            {
                "key": "include_entity_coordinates",
                "label": "Entity coordinates",
                "default": True,
            },
            {
                "key": "include_relative_bearing",
                "label": "Direction and distance",
                "default": False,
            },
        ],
        "min_enabled": 0,
    },
    "move_instructions": {
        "label": "Move instructions",
        "fields": [
            {
                "key": "include_coordinate_moves",
                "label": "Coordinate moves",
                "default": True,
            },
        ],
        "min_enabled": 0,
    },
}


@dataclass(frozen=True)
class PromptBlock:
    """One piece of a prompt layout."""

    type: BlockType
    name: str | None = None
    content: str | None = None
    options: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type}
        if self.type in ("slot", "plugin_slot"):
            assert self.name is not None
            data["name"] = self.name
            if self.options:
                data["options"] = dict(self.options)
        elif self.type == "text":
            data["content"] = self.content or ""
        elif self.type == "section":
            assert self.name is not None
            data["name"] = self.name
            data["content"] = self.content or ""
        return data


logger = logging.getLogger(__name__)

# Fixed 2.0 layout. Plugin slots are inserted before passive vision.
SYSTEM_PROMPT_LAYOUT: tuple[tuple[str, str], ...] = (
    ("slot", "grid_description"),
    ("section", "compound_rules"),
    ("slot", "move_instructions"),
    ("section", "output_format"),
    ("slot", "lorebook_constant"),
    ("slot", "area_description"),
    ("slot", "character"),
)
USER_PROMPT_LAYOUT: tuple[tuple[str, str], ...] = (
    ("slot", "lorebook_triggered"),
    ("slot", "memory"),
    ("slot", "current_situation"),
    ("slot", "passive_vision"),
)
FIXED_PROMPT_BLOCK_NAMES = frozenset(name for _, name in SYSTEM_PROMPT_LAYOUT + USER_PROMPT_LAYOUT)
_SYSTEM_BLOCK_NAMES = frozenset(name for _, name in SYSTEM_PROMPT_LAYOUT)

# Headings the renderer adds in front of user-message blocks.
USER_BLOCK_HEADINGS: dict[str, str] = {
    "memory": "Memory:",
    "passive_vision": "Passive Vision:",
}
LOREBOOK_CONSTANT_HEADING = "World info:"
LOREBOOK_TRIGGERED_HEADING = "World info (relevant now):"

# Separator / heading text blocks from pre-2.0 default layouts (dropped silently).
_LEGACY_LAYOUT_TEXT = frozenset({"", "Memory:", "Passive Vision:"})


def prompt_block_role(block: PromptBlock) -> str:
    """Return ``"system"`` or ``"user"`` for a block in the fixed layout."""
    if block.name in _SYSTEM_BLOCK_NAMES or block.name == "rules":
        return SYSTEM_ROLE
    return USER_ROLE


def _default_section_text(name: str) -> str:
    if name == "output_format":
        return compound_output_format()
    return _compound_turn_rules()


def default_prompt_blocks() -> list[PromptBlock]:
    """The fixed prompt layout (system blocks, then user blocks).

    System message: generic per-world text first (identical for every agent,
    so providers can reuse a cached prefix), then the room, then per-agent
    character text. User message: per-turn lorebook hits, memory, vision.
    """
    return _fixed_layout_blocks({}, {}, [])


def _fixed_layout_blocks(
    sections: dict[str, str],
    slot_options: dict[str, dict[str, Any]],
    plugin_slots: list[PromptBlock],
) -> list[PromptBlock]:
    blocks: list[PromptBlock] = []
    for block_type, name in SYSTEM_PROMPT_LAYOUT + USER_PROMPT_LAYOUT:
        if name == "passive_vision":
            blocks.extend(plugin_slots)
        if block_type == "section":
            content = sections.get(name)
            if content is None:
                content = _default_section_text(name)
            blocks.append(PromptBlock(type="section", name=name, content=content))
        else:
            options = slot_options.get(name)
            blocks.append(
                PromptBlock(type="slot", name=name, options=dict(options) if options else None)
            )
    return blocks


_LAYOUT_NAMES: tuple[str, ...] = tuple(
    name for _, name in SYSTEM_PROMPT_LAYOUT + USER_PROMPT_LAYOUT
)


def _layout_rank(block: PromptBlock) -> float | None:
    name = "compound_rules" if block.name == "rules" else block.name
    if name in _LAYOUT_NAMES:
        return float(_LAYOUT_NAMES.index(name))
    if name and (
        block.type == "plugin_slot"
        or (name not in KNOWN_SLOT_NAMES and _is_registered_plugin_slot(name))
    ):
        return _LAYOUT_NAMES.index("passive_vision") - 0.5
    return None


def order_blocks_for_layout(blocks: list[PromptBlock]) -> list[PromptBlock]:
    """Sort *blocks* into the fixed layout order; drop ones with no place in it."""
    ranked = [(rank, block) for block in blocks if (rank := _layout_rank(block)) is not None]
    return [block for _, block in sorted(ranked, key=lambda item: item[0])]


def canonicalize_prompt_blocks(
    blocks: list[PromptBlock],
) -> tuple[list[PromptBlock], list[str]]:
    """Map any (possibly old, custom-ordered) block list onto the fixed layout.

    Keeps edited section text, slot options and plugin slots; ignores the
    stored order. Returns ``(blocks, notes)`` where *notes* describes what was
    ignored (empty when *blocks* already matches the fixed layout).
    """
    sections: dict[str, str] = {}
    slot_options: dict[str, dict[str, Any]] = {}
    plugin_slots: list[PromptBlock] = []
    seen_plugins: set[str] = set()
    dropped: list[str] = []
    for block in blocks:
        if block.type == "section" and block.name:
            name = "compound_rules" if block.name == "rules" else block.name
            sections.setdefault(name, block.content or "")
        elif block.type == "text":
            if (block.content or "").strip() not in _LEGACY_LAYOUT_TEXT:
                dropped.append("text block")
        elif block.type in ("slot", "plugin_slot") and block.name:
            name = block.name
            if name in FIXED_PROMPT_BLOCK_NAMES:
                if block.options and name not in slot_options:
                    slot_options[name] = dict(block.options)
            elif name in ("compound_rules", "rules", "output_format"):
                continue  # slot alias of a fixed section
            elif name not in KNOWN_SLOT_NAMES and _is_registered_plugin_slot(name):
                if name not in seen_plugins:
                    seen_plugins.add(name)
                    plugin_slots.append(PromptBlock(type="plugin_slot", name=name))
            else:
                dropped.append(f"{name} slot")
    fixed = _fixed_layout_blocks(sections, slot_options, plugin_slots)
    notes: list[str] = []
    given_order = [
        (block.name if block.name != "rules" else "compound_rules")
        for block in blocks
        if block.type != "text" and block.name in {b.name for b in fixed}
    ]
    fixed_order = [b.name for b in fixed if b.name in given_order]
    if list(dict.fromkeys(given_order)) != fixed_order:
        notes.append("custom block order ignored")
    if dropped:
        notes.append("dropped " + ", ".join(sorted(set(dropped))))
    return fixed, notes


def _validate_lorebook_slot(options: dict[str, Any] | None) -> str | None:
    if not options:
        return "lorebook slot requires options with lorebook_id."
    book_id = str(options.get("lorebook_id", "")).strip()
    if not book_id:
        return "lorebook slot requires options.lorebook_id."
    unknown = set(options) - {"lorebook_id"}
    if unknown:
        return f"Unknown lorebook option(s): {', '.join(sorted(unknown))}. Allowed: lorebook_id."
    return None


def _validate_slot_options(slot_name: str, options: dict[str, Any] | None) -> str | None:
    if not options:
        return None
    if slot_name not in SLOT_SETTINGS:
        return f"Slot {slot_name!r} does not support options."
    schema = SLOT_SETTINGS[slot_name]
    allowed = {field["key"] for field in schema["fields"]}
    unknown = set(options) - allowed
    if unknown:
        allowed_list = ", ".join(sorted(allowed))
        return f"Unknown option(s) for {slot_name!r}: {', '.join(sorted(unknown))}. Allowed: {allowed_list}."
    enabled = 0
    for field in schema["fields"]:
        key = field["key"]
        if key not in options:
            if field.get("default", False):
                enabled += 1
            continue
        if bool(options[key]):
            enabled += 1
    min_enabled = int(schema.get("min_enabled", 0))
    if enabled < min_enabled:
        return f"Slot {slot_name!r} requires at least {min_enabled} enabled option(s)."
    return None


def validate_prompt_blocks(blocks: list[PromptBlock]) -> str | None:
    """Return an error message if *blocks* is invalid."""
    if not blocks:
        return "At least one prompt block is required."
    for index, block in enumerate(blocks):
        prefix = f"Block {index + 1}"
        if block.type == "slot":
            if not block.name:
                return f"{prefix}: slot block requires name."
            if block.name not in KNOWN_SLOT_NAMES and not _is_registered_plugin_slot(block.name):
                known = ", ".join(sorted(KNOWN_SLOT_NAMES))
                return f"{prefix}: unknown slot {block.name!r}. Known: {known}."
            if block.content is not None:
                return f"{prefix}: slot block must not include content."
            if block.name == "lorebook":
                opt_err = _validate_lorebook_slot(block.options)
            elif block.options:
                opt_err = _validate_slot_options(block.name, block.options)
            else:
                opt_err = None
            if opt_err:
                return f"{prefix}: {opt_err}"
        elif block.type == "plugin_slot":
            if not block.name:
                return f"{prefix}: plugin slot block requires name."
            if block.name in KNOWN_SLOT_NAMES:
                return f"{prefix}: {block.name!r} is an engine slot; use type 'slot' instead."
            if not _is_registered_plugin_slot(block.name):
                known = ", ".join(list_registered_plugin_slot_names()) or "(none)"
                return f"{prefix}: unknown plugin slot {block.name!r}. Known: {known}."
            if block.content is not None:
                return f"{prefix}: plugin slot block must not include content."
            if block.options:
                return f"{prefix}: plugin slot blocks do not support options."
        elif block.type == "text":
            if block.content is None:
                return f"{prefix}: text block requires content."
            if block.name is not None:
                return f"{prefix}: text block must not include name."
        elif block.type == "section":
            if not block.name:
                return f"{prefix}: section block requires name."
            if block.name not in EDITABLE_SECTION_NAMES:
                allowed = ", ".join(sorted(EDITABLE_SECTION_NAMES))
                return f"{prefix}: section {block.name!r} is not editable. Allowed: {allowed}."
            if block.content is None:
                return f"{prefix}: section block requires content."
        else:
            return f"{prefix}: unknown type {block.type!r}."
    return None


def prompt_blocks_from_dicts(items: list[dict[str, Any]]) -> tuple[list[PromptBlock], str | None]:
    """Parse API/JSON payloads into ``PromptBlock`` instances."""
    blocks: list[PromptBlock] = []
    for index, raw in enumerate(items):
        prefix = f"Block {index + 1}"
        if not isinstance(raw, dict):
            return [], f"{prefix}: expected an object."
        block_type = raw.get("type")
        if block_type not in ("slot", "plugin_slot", "text", "section"):
            return [], f"{prefix}: type must be slot, plugin_slot, text, or section."
        name = raw.get("name")
        content = raw.get("content")
        if name is not None:
            name = str(name).strip()
            if not name:
                name = None
        if content is not None:
            content = str(content)
        options_raw = raw.get("options")
        options: dict[str, Any] | None = None
        if options_raw is not None:
            if not isinstance(options_raw, dict):
                return [], f"{prefix}: options must be an object."
            options = {str(key): value for key, value in options_raw.items()}
        blocks.append(PromptBlock(type=block_type, name=name, content=content, options=options))
    err = validate_prompt_blocks(blocks)
    if err:
        return [], err
    return blocks, None


def render_section_block(block: PromptBlock, coordinate_mode: str = "full") -> str:
    """Render a section block, applying relative-mode overrides for known sections.

    The ``verb`` action is hidden when no turn verbs exist (same rule as the
    locked schema, see :func:`apply_turn_verb_availability`).
    """
    text = block.content or ""
    if normalize_coordinate_mode(coordinate_mode) == COORDINATE_MODE_RELATIVE:
        if block.name == "compound_rules" or block.name == "rules":
            text = compound_turn_rules_relative()
        elif block.name == "output_format":
            text = compound_output_format_relative()
    return apply_turn_verb_availability(text)


def render_lorebook_part(
    kind: str,
    ctx: PromptContext,
    *,
    agent: Agent | None = None,
    area: Area | None = None,
    lorebooks: dict[str, Lorebook] | None = None,
    lorebook_char_budget: int = DEFAULT_LOREBOOK_CHAR_BUDGET,
    lorebook_scan_config: LorebookScanConfig | None = None,
    passive_vision: str = "",
) -> str:
    """Render constant (``kind="constant"``) or keyword-triggered entries of all
    loaded lorebooks, with a heading. Returns "" when nothing applies."""
    if not lorebooks or agent is None or area is None:
        return ""
    constant_only = kind == "constant"
    corpus = ""
    if not constant_only:
        corpus = build_scan_corpus(
            agent=agent,
            area=area,
            memory_text=ctx.memory,
            passive_vision=passive_vision or ctx.passive_vision,
            scan_config=lorebook_scan_config,
        )
    bodies: list[str] = []
    for book_id in sorted(lorebooks):
        constant, triggered = split_lorebook_entries(
            lorebooks[book_id], corpus, char_budget=lorebook_char_budget
        )
        entries = constant if constant_only else triggered
        bodies.extend(entry.content.strip() for entry in entries)
    if not bodies:
        return ""
    heading = LOREBOOK_CONSTANT_HEADING if constant_only else LOREBOOK_TRIGGERED_HEADING
    return heading + "\n" + "\n\n".join(bodies)


def render_slot_block(
    block: PromptBlock,
    ctx: PromptContext,
    *,
    agent: Agent | None = None,
    area: Area | None = None,
    session: object | None = None,
    vision_units: str = "",
    units_per_tile: int | None = None,
    coordinate_mode: str = "full",
    lorebooks: dict[str, Lorebook] | None = None,
    lorebook_char_budget: int = DEFAULT_LOREBOOK_CHAR_BUDGET,
    lorebook_scan_config: LorebookScanConfig | None = None,
    passive_vision: str = "",
) -> str:
    """Render one slot block, applying per-block options when supported."""
    assert block.name is not None
    if block.name in ("lorebook_constant", "lorebook_triggered"):
        return render_lorebook_part(
            "constant" if block.name == "lorebook_constant" else "triggered",
            ctx,
            agent=agent,
            area=area,
            lorebooks=lorebooks,
            lorebook_char_budget=lorebook_char_budget,
            lorebook_scan_config=lorebook_scan_config,
            passive_vision=passive_vision,
        )
    if block.name == "lorebook":
        if agent is None or area is None or not block.options:
            return ""
        book_id = str(block.options.get("lorebook_id", "")).strip()
        books = lorebooks or {}
        book = books.get(book_id)
        if book is None:
            return ""
        corpus = build_scan_corpus(
            agent=agent,
            area=area,
            memory_text=ctx.memory,
            passive_vision=passive_vision,
            scan_config=lorebook_scan_config,
        )
        return render_lorebook(book, corpus, char_budget=lorebook_char_budget)
    if block.name == "character":
        return render_character_slot(ctx, block.options)
    if block.name == "current_situation":
        from campaign_rpg_engine.situation import render_current_situation

        return render_current_situation(agent, area, session)  # type: ignore[arg-type]
    if block.name == "passive_vision":
        speech = getattr(session, "speech", None)
        return render_passive_vision_slot(
            ctx,
            block.options,
            agent=agent,
            area=area,
            vision_units=vision_units,
            units_per_tile=units_per_tile,
            coordinate_mode=coordinate_mode,
            listen_hints=(
                speech.listen_hints_for(agent, area)
                if speech is not None and agent is not None and area is not None
                else None
            ),
        )
    if block.name == "move_instructions":
        return render_move_instructions_slot(
            ctx,
            block.options,
            agent=agent,
            area=area,
            vision_units=vision_units,
            units_per_tile=units_per_tile,
            coordinate_mode=coordinate_mode,
        )
    if block.name == "grid_description":
        return render_grid_description_slot(
            ctx,
            area=area,
            coordinate_mode=coordinate_mode,
            vision_units=vision_units,
            units_per_tile=units_per_tile,
        )
    if block.name == "look_and_interact":
        return render_look_and_interact_slot(
            ctx,
            agent=agent,
            area=area,
            vision_units=vision_units,
            units_per_tile=units_per_tile,
        )
    if _is_registered_plugin_slot(block.name):
        if session is None or agent is None or area is None:
            return ""
        from campaign_rpg_engine.prompt_slots.registry import render_registered_prompt_slot
        from campaign_rpg_engine.session import Session

        if not isinstance(session, Session):
            return ""
        return render_registered_prompt_slot(
            block.name,
            session=session,
            agent=agent,
            area=area,
            ctx=ctx,
            options=block.options,
        )
    return prompt_context_slots(ctx).get(block.name, "")


def render_prompt_messages(
    blocks: list[PromptBlock],
    ctx: PromptContext,
    *,
    agent: Agent | None = None,
    area: Area | None = None,
    session: object | None = None,
    vision_units: str = "",
    units_per_tile: int | None = None,
    coordinate_mode: str = "full",
    lorebooks: dict[str, Lorebook] | None = None,
    lorebook_char_budget: int = DEFAULT_LOREBOOK_CHAR_BUDGET,
    lorebook_scan_config: LorebookScanConfig | None = None,
    passive_vision: str = "",
) -> PromptMessages:
    """Render *blocks* in the fixed layout order into system + user text.

    Only the given blocks are rendered (sessions always pass the full fixed
    layout, see :func:`canonicalize_prompt_blocks`); their list order is
    ignored. Legacy blocks with no place in the layout (``text``, per-book
    ``lorebook``, ``look_and_interact``) render nothing. Empty blocks (e.g. lorebooks with nothing loaded or matched) are left out
    entirely, headings included. Non-empty blocks are separated by one blank
    line.
    """
    vision_text = passive_vision or ctx.passive_vision
    parts: dict[str, list[str]] = {SYSTEM_ROLE: [], USER_ROLE: []}
    for block in order_blocks_for_layout(blocks):
        if block.type == "section":
            text = render_section_block(block, coordinate_mode)
        else:
            text = render_slot_block(
                block,
                ctx,
                agent=agent,
                area=area,
                session=session,
                vision_units=vision_units,
                units_per_tile=units_per_tile,
                coordinate_mode=coordinate_mode,
                lorebooks=lorebooks,
                lorebook_char_budget=lorebook_char_budget,
                lorebook_scan_config=lorebook_scan_config,
                passive_vision=vision_text,
            )
        text = (text or "").strip()
        heading = USER_BLOCK_HEADINGS.get(block.name or "")
        if heading is not None:
            # Memory / Passive Vision keep their heading even when empty (pre-2.0 behavior).
            text = f"{heading}\n{text}".rstrip()
        if not text:
            continue
        parts[prompt_block_role(block)].append(text)
    return PromptMessages(
        system="\n\n".join(parts[SYSTEM_ROLE]),
        user="\n\n".join(parts[USER_ROLE]),
    )


def render_prompt_blocks(
    blocks: list[PromptBlock],
    ctx: PromptContext,
    **kwargs: Any,
) -> str:
    """Render *blocks* as one string (system + blank line + user)."""
    return render_prompt_messages(blocks, ctx, **kwargs).combined()


def enrich_blocks_with_previews(
    blocks: list[PromptBlock],
    ctx: PromptContext,
    *,
    agent: Agent | None = None,
    area: Area | None = None,
    session: object | None = None,
    vision_units: str = "",
    units_per_tile: int | None = None,
    coordinate_mode: str = "full",
    lorebooks: dict[str, Lorebook] | None = None,
    lorebook_char_budget: int = DEFAULT_LOREBOOK_CHAR_BUDGET,
    lorebook_scan_config: LorebookScanConfig | None = None,
    passive_vision: str = "",
) -> list[dict[str, Any]]:
    """Serialize blocks and attach rendered previews for slot rows."""
    vision_text = passive_vision or ctx.passive_vision
    enriched: list[dict[str, Any]] = []
    fixed, _ = canonicalize_prompt_blocks(blocks)
    for block in fixed:
        data = block.to_dict()
        data["role"] = prompt_block_role(block)
        data["fixed"] = block.type != "plugin_slot"
        if block.type in ("slot", "plugin_slot"):
            data["preview"] = render_slot_block(
                block,
                ctx,
                agent=agent,
                area=area,
                session=session,
                vision_units=vision_units,
                units_per_tile=units_per_tile,
                coordinate_mode=coordinate_mode,
                lorebooks=lorebooks,
                lorebook_char_budget=lorebook_char_budget,
                lorebook_scan_config=lorebook_scan_config,
                passive_vision=vision_text,
            )
        elif block.type == "section":
            data["preview"] = render_section_block(block, coordinate_mode)
        enriched.append(data)
    return enriched


def prompt_slot_catalog(ctx: PromptContext) -> list[dict[str, Any]]:
    """JSON-friendly slot list with descriptions and full rendered previews."""
    slots = prompt_context_slots(ctx)
    items: list[dict[str, Any]] = []
    for name in sorted(slots):
        if name == "rules":
            continue
        items.append(
            {
                "name": name,
                "description": SLOT_DESCRIPTIONS.get(name, ""),
                "preview": slots[name],
            }
        )
    return items


def _default_section_content() -> dict[str, str]:
    content: dict[str, str] = {}
    for block in default_prompt_blocks():
        if block.type == "section" and block.name is not None:
            content[block.name] = block.content or ""
    return content


def prompt_block_catalog() -> dict[str, Any]:
    """Describe the prompt layout for campaign-rpg-studio.

    2.0: the layout is fixed (``fixed_layout``); only plugin slots can be added
    or removed. Section text and slot options remain editable.
    """
    section_defaults = _default_section_content()
    section_options = [
        {
            "name": name,
            "description": SLOT_DESCRIPTIONS.get(name, ""),
            "default_content": section_defaults.get(name, ""),
        }
        for name in sorted(EDITABLE_SECTION_NAMES)
    ]
    from campaign_rpg_engine.prompt_slots.registry import (
        get_prompt_slot_registration,
        list_registered_prompt_slots,
    )

    plugin_slot_options = []
    for name in list_registered_prompt_slots():
        if name in KNOWN_SLOT_NAMES:
            continue
        reg = get_prompt_slot_registration(name)
        plugin_slot_options.append(
            {
                "name": name,
                "description": reg.description if reg else "",
            }
        )
    return {
        "block_types": [
            {
                "type": "plugin_slot",
                "label": "Plugin slot",
                "description": "Content from an enabled plugin prompt slot (user message, before passive vision).",
                "options": plugin_slot_options,
            },
        ],
        "fixed_layout": {
            SYSTEM_ROLE: [name for _, name in SYSTEM_PROMPT_LAYOUT],
            USER_ROLE: [name for _, name in USER_PROMPT_LAYOUT],
        },
        "section_defaults": section_options,
        "slot_settings": SLOT_SETTINGS,
        "lorebook_slot": {
            "name": "lorebook",
            "description": SLOT_DESCRIPTIONS["lorebook"],
            "requires_option": "lorebook_id",
        },
    }
