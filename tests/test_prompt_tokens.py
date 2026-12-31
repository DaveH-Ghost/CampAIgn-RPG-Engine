"""Default prompt token budget regression tests (V0.4.4)."""

from campaign_rpg_engine.llm.prompt_context import build_prompt_context
from campaign_rpg_engine.llm.token_estimate import (
    DEFAULT_PROMPT_TOKEN_BUDGET,
    estimate_prompt_tokens,
)
from campaign_rpg_engine.session import Session


def test_default_prompt_token_budget():
    session = Session.from_default()
    tokens = estimate_prompt_tokens(session.build_prompt())
    assert tokens <= DEFAULT_PROMPT_TOKEN_BUDGET, (
        f"Default prompt est. {tokens} tokens exceeds budget {DEFAULT_PROMPT_TOKEN_BUDGET}"
    )


def test_compound_rules_section_budget():
    session = Session.from_default()
    agent = session.get_active_agent()
    ctx = build_prompt_context(agent, session.get_area_for_agent(agent))
    rules_tokens = estimate_prompt_tokens(ctx.compound_rules)
    # 350 before say/shout/tone/listen (2.0 dev) added about 110.
    # Dec 31: shout left, "everyone" joined the say line and emotes say who sees them.
    assert rules_tokens <= 480, f"compound_rules est. {rules_tokens} tokens (max 480)"
