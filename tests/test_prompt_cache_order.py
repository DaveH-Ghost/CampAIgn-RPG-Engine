"""Default prompt layout is ordered for prefix caching."""

from campaign_rpg_engine.prompt_blocks import (
    PromptBlock,
    default_prompt_blocks,
)
from campaign_rpg_engine.session import Session


def _names(blocks):
    return [b.name if b.type != "text" else repr(b.content) for b in blocks]


def test_default_prompt_blocks_cache_friendly_order():
    blocks = default_prompt_blocks()
    order = [b.name for b in blocks if b.type != "text"]
    assert order == [
        "grid_description",
        "compound_rules",
        "move_instructions",
        "output_format",
        "area_description",
        "character",
        "memory",
        "passive_vision",
    ]


def test_default_prompt_static_prefix_shared_between_agents():
    session = Session.from_default()
    prompt_a = session.build_prompt()
    # Static rules and JSON format precede the character block.
    assert prompt_a.index("Compound turn order") < prompt_a.index("You are ")
    assert prompt_a.index("JSON only (no markdown):") < prompt_a.index("You are ")
    assert prompt_a.index("JSON only (no markdown):") < prompt_a.index("Passive Vision:")
    assert prompt_a.index("Memory:") < prompt_a.index("Passive Vision:")


def test_custom_prompt_block_order_is_kept_verbatim():
    session = Session.from_default()
    # Relative mode replaces custom rules text, so keep this order check in full mode.
    session.set_coordinate_mode("full")
    legacy = [
        PromptBlock(type="slot", name="character"),
        PromptBlock(type="text", content="\n\nPassive Vision:\n"),
        PromptBlock(type="slot", name="passive_vision"),
        PromptBlock(type="text", content="\n\n"),
        PromptBlock(type="section", name="compound_rules", content="OLD CUSTOM RULES"),
        PromptBlock(type="text", content="\n\nMemory:\n"),
        PromptBlock(type="slot", name="memory"),
    ]
    assert session.set_prompt_blocks(legacy) is None
    assert session.get_prompt_blocks() == legacy
    prompt = session.build_prompt()
    assert prompt.startswith("You are Explorer.")
    assert prompt.index("Passive Vision:") < prompt.index("OLD CUSTOM RULES")
    assert prompt.index("OLD CUSTOM RULES") < prompt.index("Memory:")

    from campaign_rpg_engine.session_persistence import (
        build_save_snapshot,
        load_session_from_snapshot,
    )

    restored = load_session_from_snapshot(build_save_snapshot(session))
    assert not restored.prompt_blocks_use_default()
    assert restored.get_prompt_blocks() == legacy
    assert restored.build_prompt() == prompt
