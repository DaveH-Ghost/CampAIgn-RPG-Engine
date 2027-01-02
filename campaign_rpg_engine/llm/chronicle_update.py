"""Chronicle v2 card update: one AI call for people and places (R1-R6, A1-A2).

Each card is a score from -10 to +10 and one paragraph. A person's paragraph holds
how the character feels about them *and* what they know about them (R4, changed
Jan 1): a second net for facts the memory slots miss. Reuses Affinity 2.0's
score ladder and reply checker.

The same call rates each memory's importance from 1 to 10 (Jan 1 2027, measured
first): how much the character would care to remember it. Version 3 (Jan 2 2027, on
trial) also lists each memory's facts: an old memory shows only its facts on the desk.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from campaign_rpg_engine.llm.affinity_update import (
    _extract_json_array,
    parse_and_validate_affinity_updates,
)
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
    memory_count: int = 0,
    want_facts: bool = False,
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
            others = ", ".join(str(n) for n in card.get("names") or []) or "(none yet)"
            people.append(
                f"{block}\nOther names: {others}"
                f"\nWhen to emit +1: {plus_guidance(score, name)}"
                f"\nWhen to emit -1: {minus_guidance(score, name)}"
            )
    identity = format_consolidation_identity_preamble(
        personality=personality, appearance=appearance, other_agents=other_agents
    )
    if memory_count and want_facts:
        importance_rules = f"""- Also rate each numbered memory's importance from 1 to 10: how much {agent_name} would
  care to remember it later. 1-2: routine (small talk, greetings, chores done again, moving
  about). 3-5: ordinary moments with some personal meaning. 6-8: something new and lasting
  (a fact learned about someone or the world, a plan, a promise, a first meeting). 9-10: big
  events that change things for {agent_name}.
- Also list each numbered memory's facts. Later {agent_name} will see these facts in place of the
  memory, so they hold everything worth remembering:
  - Go through the memory line by line. For every line that says something new (about a
    person, a place, a plan or the world), write at least one fact. Side remarks count: a
    detail mentioned in passing, in a line about something else, still gets its own fact.
  - Facts learned about people: anything said about a person, by them or by someone else (who
    they are, what they do, where they work or live, their family, habits, plans, anything that
    identifies them), gets its own fact naming that person, even if it came up in passing.
  - Every number, name, job, workplace, place, day and time mentioned must appear in a fact.
  - Someone who reads only your facts must be able to answer any question about this memory:
    who, what, where, when, how many, what job, what plan, what was promised or kept secret.
  - One short sentence per fact, written to {agent_name} as "you", saying who said or did what
    (by name) and to whom; note anything told in secret and who asked you to keep it, and how
    you felt about it. Use only what the memory shows.
- Reply with one raw JSON object, starting with {{ and ending with }}, facts first:
  {{"facts": [one list of fact sentences per memory, in order: {memory_count} lists],
   "importance": [one number per memory, in order: {memory_count} numbers],
   "cards": [{{"agent_id": "...", "name": "...", "names": ["..."], "delta": -2|-1|0|1|2, "summary": "..."}}, ...]}}
"""
    elif memory_count:
        importance_rules = f"""- Also rate each numbered memory's importance from 1 to 10: how much {agent_name} would
  care to remember it later. 1-2: routine (small talk, greetings, chores done again, moving
  about). 3-5: ordinary moments with some personal meaning. 6-8: something new and lasting
  (a fact learned about someone or the world, a plan, a promise, a first meeting). 9-10: big
  events that change things for {agent_name}.
- Reply with one raw JSON object, starting with {{ and ending with }}:
  {{"cards": [{{"agent_id": "...", "name": "...", "names": ["..."], "delta": -2|-1|0|1|2, "summary": "..."}}, ...],
   "importance": [one number per memory, in order: {memory_count} numbers]}}
"""
    else:
        importance_rules = """- Reply with one raw JSON array, starting with [ and ending with ]. Each item:
  {"agent_id": "...", "name": "...", "names": ["..."], "delta": -2|-1|0|1|2, "summary": "..."}
"""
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
- Score changes come from these memories: -2, -1, 0, +1 or +2. Save +2 and -2 for big
  events (rescue, betrayal, a major kindness or insult, winning or losing something that mattered).
  Small talk or merely being nearby is 0. For a place, the score is how {agent_name} feels about being there.
- Judge from {agent_name}'s point of view and personality: what they wanted, what they won or lost.
- Write the paragraph to {agent_name} as "you" and "your", as if talking to them directly.
- A person's paragraph holds how you feel about them AND what you know about them: facts you
  learned (job, where they work, habits, usual order, plans, what they are saving for, what they
  told you or asked you to keep quiet), promises and shared history. Keep what still holds from the
  current paragraph and add what is new; when space is tight, drop small talk first.
- A person's "names": every other name {agent_name} might hear or read for them: surname, nickname,
  title (like "Mr. Sato" or "田中さん"), and their name written in every language and script used in
  these memories, with its common spellings (for example ヴィクター and ビクター for Victor). Keep the
  ones already listed under "Other names". A place gets an empty list.
- A place's paragraph: what it is like, what happened there, who you meet there.
- Someone you only saw or heard about in these memories gets 0; still add anything you learned about them.
- Use only the people, places and events in these memories. At most {max_chars} characters per paragraph.
- Scores stay between -10 and 10: at 9 the most is +1, at 10 the most is 0; at -9 the least is -1, at -10 the least is 0.
{importance_rules}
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
    memory_count: int = 0,
    want_facts: bool = False,
) -> tuple[list[dict[str, Any]], list[int] | None, list[list[str]] | None]:
    """Ask the model for every card's change, and each memory's importance when
    *memory_count* is given (and facts with *want_facts*). Raises on a bad card reply;
    a bad or missing importance or fact list gives None (it never fails the update)."""
    if not cards:
        return [], None, None
    prompt = build_card_update_prompt(
        agent_name=agent_name,
        memories=memories,
        cards=cards,
        max_chars=max_chars,
        personality=personality,
        appearance=appearance,
        other_agents=other_agents,
        memory_count=memory_count,
        want_facts=want_facts,
    )
    response = get_text_completion(prompt, temperature=0.2)
    raw = str(response.parsed).strip()
    if not raw:
        raise RuntimeError("LLM returned an empty card update")
    card_rows, importance = split_card_reply(raw, memory_count)
    facts = split_facts(raw, memory_count) if want_facts else None
    updates = parse_and_validate_affinity_updates(
        card_rows, candidates=cards, max_summary_chars=max_chars, allow_double_delta=True
    )
    other_names = split_names(card_rows)
    for row in updates:
        if other_names.get(row["agent_id"]):
            row["names"] = other_names[row["agent_id"]]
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
        result=json.dumps({"cards": updates, "importance": importance, "facts": facts}),
        tokens=tokens,
    )
    return updates, importance, facts


def split_names(card_rows: str) -> dict[str, list[str]]:
    """Each card's other names (Jan 2 2027: a Japanese question wrote Owen as オーウェン,
    so his card never came up). Short strings only; anything odd is skipped."""
    try:
        rows = json.loads(card_rows)
    except json.JSONDecodeError:
        return {}
    out: dict[str, list[str]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("names"), list):
            continue
        names = [
            str(n).strip() for n in row["names"] if isinstance(n, str) and 0 < len(n.strip()) <= 40
        ]
        if names:
            out[str(row.get("agent_id", ""))] = list(dict.fromkeys(names))
    return out


def split_card_reply(raw: str, memory_count: int) -> tuple[str, list[int] | None]:
    """The card rows (as JSON text for the card checker) and the importance list.
    A plain array is cards only. Importance must be *memory_count* whole numbers;
    each is kept within 1-10, and anything else gives None."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    start = min((i for i in (cleaned.find("{"), cleaned.find("[")) if i >= 0), default=-1)
    if start < 0 or cleaned[start] == "[":
        return raw, None
    try:
        data = json.loads(cleaned[start : cleaned.rfind("}") + 1])
    except json.JSONDecodeError:
        return json.dumps(_extract_json_array(raw)), None
    if not isinstance(data, dict):
        return raw, None
    cards = json.dumps(data.get("cards") or [])
    values = data.get("importance")
    if not isinstance(values, list) or len(values) != memory_count:
        return cards, None
    try:
        return cards, [max(1, min(10, int(v))) for v in values]
    except (TypeError, ValueError):
        return cards, None


def split_facts(raw: str, memory_count: int) -> list[list[str]] | None:
    """The fact lists (version 3): one list of sentences per memory, in order.
    Anything else gives None, and those memories keep their full text."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(cleaned[cleaned.find("{") : cleaned.rfind("}") + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    values = data.get("facts") if isinstance(data, dict) else None
    if not isinstance(values, list) or len(values) != memory_count:
        return None
    out: list[list[str]] = []
    for item in values:
        if isinstance(item, str):
            item = [item]
        if not isinstance(item, list):
            return None
        out.append([str(f).strip() for f in item if str(f).strip()])
    return out
