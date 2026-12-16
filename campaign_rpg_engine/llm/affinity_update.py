"""LLM affinity consolidation (Call B) — window-only relationship updates."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from campaign_rpg_engine.llm.client import get_text_completion
from campaign_rpg_engine.llm.memory_summary import log_consolidation_error
from campaign_rpg_engine.log_utils import log_turn
from campaign_rpg_engine.memory_modules.affinity_ladder import (
    DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS,
    minus_guidance,
    plus_guidance,
)


def build_affinity_update_prompt(
    *,
    agent_name: str,
    batch_text: str,
    candidates: list[dict[str, Any]],
    max_summary_chars: int = DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS,
    personality: str = "",
    appearance: str = "",
    other_agents: Sequence[tuple[str, str]] = (),
    merge_summaries: bool = False,
    second_person: bool = False,
) -> str:
    """
    Build the Call B prompt.

    ``merge_summaries=False`` (affinity): the blurb is a full replacement.
    ``merge_summaries=True`` (affinity_2): the model must keep important prior
    facts and add new ones, still within ``max_summary_chars``.
    ``second_person=False`` (affinity): no point-of-view instruction is added.
    ``second_person=True`` (affinity_2): relationship summaries must address the
    owner as "you" / "your" instead of naming the owner in the third person, and
    prior third-person facts are rewritten into second person when merging.
    """
    from campaign_rpg_engine.llm.memory_summary import format_consolidation_identity_preamble

    blocks: list[str] = []
    for entry in candidates:
        name = str(entry.get("name") or entry["agent_id"])
        score = int(entry.get("score", 0))
        prior = str(entry.get("summary") or "").strip() or "(none yet)"
        blocks.append(
            f"""### {name} (id={entry["agent_id"]})
Current affinity: {score}
Prior relationship summary: {prior}
When to emit +1: {plus_guidance(score, name)}
When to emit -1: {minus_guidance(score, name)}"""
        )
    candidate_block = "\n\n".join(blocks)
    identity = format_consolidation_identity_preamble(
        personality=personality,
        appearance=appearance,
        other_agents=other_agents,
    )
    if merge_summaries:
        summary_mode = (
            "(merge: keep the important facts from the prior summary that still hold and\n"
            "add what is new from this window)"
        )
        summary_rule = (
            "- Relationship summary: MERGE the prior summary with this window. Keep important\n"
            "  prior facts (promises, debts, betrayals, help given, shared history) even if this\n"
            "  window does not mention them; add the new facts; drop trivia first when space is\n"
            f"  tight. At most {max_summary_chars} characters, concrete facts\n"
            "  (“She covered for you on watch”), not adjective stacks."
        )
    else:
        summary_mode = "(full replacement)"
        summary_rule = (
            f"- Relationship summary: 1–2 short sentences, at most {max_summary_chars} characters,\n"
            "  concrete facts (“She covered for you on watch”), not adjective stacks."
        )
    point_of_view_rule = ""
    if second_person:
        point_of_view_rule = (
            f"- Relationship summary point of view: write it in second person, addressing\n"
            f"  {agent_name} as “you” / “your”. Refer to {agent_name} only as “you”, never by\n"
            f"  name or as “he” / “she” (e.g. “You ate a plain cookie while the Explorer\n"
            f"  watched”, “You think he is smug”). Name or refer to the other agent as usual.\n"
            "- If the prior summary refers to you in the third person, rewrite those facts\n"
            "  into second person while keeping their meaning.\n"
        )
    return f"""You update relationship affinities for {agent_name} in a grid-area RPG simulation.

{identity}

You receive ONLY the recent turn window below (not any long-term rolling chronicle).
Award affinity deltas ONLY from events in that window. Use prior relationship summaries
for continuity of the short blurb — do NOT re-score old history that is not reflected
in this window. Prefer delta 0 when nothing relationship-relevant happened.

For each listed agent, return an updated short relationship summary {summary_mode}
and a delta of -1, 0, or +1 following the per-score guidance.

Rules:
- Score deltas must come from THIS WINDOW only.
{summary_rule}
{point_of_view_rule}- Match pronouns and gendered language to {agent_name}'s personality and appearance above
  (do not default to “he” / “she” without that context).
- Do not invent agents or events.
- At affinity 10 never emit +1; at -10 never emit -1.
- Respond with ONLY a JSON array (no markdown fences). Each item:
  {{"agent_id": "...", "name": "...", "delta": -1|0|1, "summary": "..."}}
- Include every listed candidate when possible; omitted candidates are treated as
  delta 0 with no relationship-summary change.

Candidates:
{candidate_block}

Turn window:
{batch_text}
""".strip()


def _looks_like_missing_leading_bracket(content: str) -> bool:
    """Featherless DeepSeek often returns array bodies without the opening ``[``."""
    text = content.strip()
    return (
        bool(text)
        and not text.startswith("[")
        and text.endswith("]")
        and text.lstrip().startswith("{")
    )


def _json_array_repair_candidates(cleaned: str) -> list[str]:
    """
    Build parse attempts for common Featherless bracket mistakes.

    Outer structure must be a JSON **array** ``[{...}, ...]``. Item objects use
    ``{}``; the wrapper uses ``[]``. Repairs:

    - missing leading ``[`` when body ends with ``]``
    - missing leading ``[`` and/or trailing ``]`` when body is ``{...}`` / ``{...},{...}``
    - leading ``[`` but trailing ``}`` instead of ``]``
    - outer curly wrapper ``{{...},{...}}`` → ``[{...},{...}]``
    """
    text = cleaned.strip()
    if not text:
        return [cleaned]

    candidates = [text]
    starts_obj = text.lstrip().startswith("{")
    starts_arr = text.startswith("[")
    ends_arr = text.endswith("]")
    ends_obj = text.endswith("}")

    if starts_obj and ends_arr and not starts_arr:
        candidates.append("[" + text.lstrip())
    if starts_obj and ends_obj and not starts_arr:
        candidates.append("[" + text.lstrip() + "]")
    if starts_arr and ends_obj:
        candidates.append(text[:-1] + "]")
    # Model wrapped the array in `{}` instead of `[]`: {{...},{...}} → [{...},{...}]
    if text.startswith("{{") and text.endswith("}}") and len(text) >= 4:
        candidates.append("[" + text[1:-1] + "]")

    # De-dupe while preserving order
    seen: set[str] = set()
    out: list[str] = []
    for item in candidates:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _extract_json_array(text: str) -> list[Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    candidates = _json_array_repair_candidates(cleaned)

    last_exc: json.JSONDecodeError | None = None
    for candidate in candidates:
        try:
            data = json.loads(candidate)
            break
        except json.JSONDecodeError as exc:
            last_exc = exc
    else:
        match = re.search(r"\[[\s\S]*\]", cleaned)
        if match is None:
            for candidate in candidates[1:]:
                match = re.search(r"\[[\s\S]*\]", candidate)
                if match is not None:
                    break
        if match is None:
            if last_exc is not None:
                raise last_exc
            raise json.JSONDecodeError("Expecting value", cleaned, 0)
        data = json.loads(match.group(0))

    if not isinstance(data, list):
        raise ValueError("Affinity consolidator must return a JSON array")
    return data


def parse_and_validate_affinity_updates(
    raw: str,
    *,
    candidates: list[dict[str, Any]],
    max_summary_chars: int = DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS,
) -> list[dict[str, Any]]:
    by_id = {str(c["agent_id"]): c for c in candidates}
    rows = _extract_json_array(raw)
    seen: set[str] = set()
    parsed: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Affinity update rows must be objects")
        agent_id = str(row.get("agent_id", "")).strip()
        if agent_id not in by_id:
            raise ValueError(f"Unknown affinity agent_id {agent_id!r}")
        if agent_id in seen:
            raise ValueError(f"Duplicate affinity agent_id {agent_id!r}")
        seen.add(agent_id)
        try:
            delta = int(row.get("delta", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid delta for {agent_id}") from exc
        if delta not in (-1, 0, 1):
            raise ValueError(f"Delta for {agent_id} must be -1, 0, or 1 (got {delta})")
        score = int(by_id[agent_id].get("score", 0))
        if score >= 10 and delta == 1:
            raise ValueError(f"Cannot +1 affinity for {agent_id} at MAX")
        if score <= -10 and delta == -1:
            raise ValueError(f"Cannot -1 affinity for {agent_id} at MIN")
        summary = str(row.get("summary", "")).strip()
        if len(summary) > max_summary_chars:
            summary = summary[: max_summary_chars - 1] + "…"
        name = str(row.get("name") or by_id[agent_id].get("name") or agent_id)
        parsed[agent_id] = {
            "agent_id": agent_id,
            "name": name,
            "delta": delta,
            "summary": summary,
        }

    # Omitted candidates → no change (delta 0, keep prior relationship summary).
    out: list[dict[str, Any]] = []
    for candidate in candidates:
        agent_id = str(candidate["agent_id"])
        if agent_id in parsed:
            out.append(parsed[agent_id])
            continue
        out.append(
            {
                "agent_id": agent_id,
                "name": str(candidate.get("name") or agent_id),
                "delta": 0,
                "summary": str(candidate.get("summary") or "").strip(),
            }
        )
    return out


def generate_affinity_updates(
    *,
    agent_name: str,
    batch_text: str,
    candidates: list[dict[str, Any]],
    max_summary_chars: int = DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS,
    turn_number: int | None = None,
    personality: str = "",
    appearance: str = "",
    other_agents: Sequence[tuple[str, str]] = (),
    merge_summaries: bool = False,
    second_person: bool = False,
) -> list[dict[str, Any]]:
    """Call the LLM for affinity deltas + relationship blurbs (Call B)."""
    if not candidates:
        return []
    prompt = build_affinity_update_prompt(
        agent_name=agent_name,
        batch_text=batch_text,
        candidates=candidates,
        max_summary_chars=max_summary_chars,
        personality=personality,
        appearance=appearance,
        other_agents=other_agents,
        merge_summaries=merge_summaries,
        second_person=second_person,
    )
    raw_output: str | None = None
    turn = turn_number or 0
    try:
        response = get_text_completion(prompt, temperature=0.2)
        raw_output = response.raw_response
        raw = str(response.parsed).strip()
        if not raw:
            raise RuntimeError("LLM returned empty affinity update")
        updates = parse_and_validate_affinity_updates(
            raw,
            candidates=candidates,
            max_summary_chars=max_summary_chars,
        )

        tokens = None
        if response.total_tokens is not None:
            tokens = {
                "prompt": response.prompt_tokens,
                "completion": response.completion_tokens,
                "total": response.total_tokens,
            }
        log_turn(
            turn,
            phase="memory_affinity",
            prompt=prompt,
            raw_output=response.raw_response,
            result=json.dumps(updates),
            tokens=tokens,
        )
        return updates
    except Exception as exc:
        log_consolidation_error(
            "Affinity consolidation failed",
            exc,
            turn_number=turn,
            phase="memory_affinity",
            prompt=prompt,
            raw_output=raw_output,
        )
        raise
