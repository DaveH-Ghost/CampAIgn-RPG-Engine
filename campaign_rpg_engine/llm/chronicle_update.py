"""Chronicle v2 card update: one AI call for people and places (R1-R6, A1-A2).

Each card is a score from -10 to +10 and one paragraph. A person's paragraph holds
how the character feels about them *and* what they know about them (R4, changed
Jan 1): a second net for facts the memory slots miss. Reuses Affinity 2.0's
score ladder and reply checker.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from campaign_rpg_engine.llm.affinity_update import parse_and_validate_affinity_updates
from campaign_rpg_engine.llm.client import get_text_completion
from campaign_rpg_engine.llm.memory_summary import format_consolidation_identity_preamble
from campaign_rpg_engine.log_utils import log_turn
from campaign_rpg_engine.memory_modules.affinity_ladder import minus_guidance, plus_guidance

PLACE_PREFIX = "place:"


def build_card_update_prompt(
    *,
    agent_name: str,
    memories: str,
    cards: list[dict[str, Any]],
    max_chars: int,
    personality: str = "",
    appearance: str = "",
    other_agents: Sequence[tuple[str, str]] = (),
) -> str:
    people: list[str] = []
    places: list[str] = []
    for card in cards:
        key = str(card["agent_id"])
        name = str(card.get("name") or key)
        score = int(card.get("score", 0))
        note = str(card.get("summary") or "").strip() or "(none yet)"
        block = f"### {name} (id={key})\nCurrent score: {score}\nCurrent paragraph: {note}"
        if key.startswith(PLACE_PREFIX):
            places.append(block)
        else:
            people.append(
                f"{block}\nWhen to emit +1: {plus_guidance(score, name)}"
                f"\nWhen to emit -1: {minus_guidance(score, name)}"
            )
    identity = format_consolidation_identity_preamble(
        personality=personality, appearance=appearance, other_agents=other_agents
    )
    sections = []
    if people:
        sections.append("People:\n\n" + "\n\n".join(people))
    if places:
        sections.append("Places:\n\n" + "\n\n".join(places))
    return f"""You keep {agent_name}'s cards about the people and places in their life, in a role-playing game.

{identity}

Below are {agent_name}'s latest memories. For each person and place listed, return a score change
and an updated paragraph.

Rules:
- Score changes come from THESE memories only: -2, -1, 0, +1 or +2. Use +2 or -2 only for big
  events (rescue, betrayal, a major kindness or insult, winning or losing something that mattered).
  Small talk or merely being nearby is 0. For a place, the score is how {agent_name} feels about being there.
- Judge from {agent_name}'s point of view and personality: what they wanted, what they won or lost.
- Write the paragraph to {agent_name} as "you" (never by name or as "he" / "she").
- A person's paragraph holds how you feel about them AND what you know about them: facts you
  learned (job, where they work, habits, usual order, plans, what they are saving for, what they
  told you or asked you to keep quiet), promises and shared history. Keep what still holds from the
  current paragraph and add what is new; when space is tight, drop small talk first.
- A place's paragraph: what it is like, what happened there, who you meet there.
- Someone who did not deal with you in these memories gets 0; still add anything you learned about them.
- Do not invent people, places or events. At most {max_chars} characters per paragraph.
- At score 9 never +2, at 10 never +1 or +2; at -9 never -2, at -10 never -1 or -2.
- Reply with ONLY a JSON array (no markdown fences). Each item:
  {{"agent_id": "...", "name": "...", "delta": -2|-1|0|1|2, "summary": "..."}}

{chr(10).join(sections)}

Memories:
{memories}
""".strip()


def generate_card_updates(
    *,
    agent_name: str,
    memories: str,
    cards: list[dict[str, Any]],
    max_chars: int,
    turn_number: int = 0,
    personality: str = "",
    appearance: str = "",
    other_agents: Sequence[tuple[str, str]] = (),
) -> list[dict[str, Any]]:
    """Ask the model for every card's change. Raises on a bad reply."""
    if not cards:
        return []
    prompt = build_card_update_prompt(
        agent_name=agent_name,
        memories=memories,
        cards=cards,
        max_chars=max_chars,
        personality=personality,
        appearance=appearance,
        other_agents=other_agents,
    )
    response = get_text_completion(prompt, temperature=0.2)
    raw = str(response.parsed).strip()
    if not raw:
        raise RuntimeError("LLM returned an empty card update")
    updates = parse_and_validate_affinity_updates(
        raw, candidates=cards, max_summary_chars=max_chars, allow_double_delta=True
    )
    tokens = None
    if response.total_tokens is not None:
        tokens = {
            "prompt": response.prompt_tokens,
            "completion": response.completion_tokens,
            "total": response.total_tokens,
        }
    log_turn(
        turn_number,
        phase="memory_chronicle_cards",
        prompt=prompt,
        raw_output=response.raw_response,
        result=json.dumps(updates),
        tokens=tokens,
    )
    return updates
