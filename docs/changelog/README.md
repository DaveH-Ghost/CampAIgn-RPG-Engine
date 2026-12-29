# Changelog & version history

Release notes and historical implementation checklists for CampAIgn-RPG-Engine.

**Current:** [v2.0.2-changelog.md](v2.0.2-changelog.md) — movement fixes (no walking through walls at unlimited speed, no diagonal squeeze between blocked corners) and a clearer error for interact on a person. Upgrading from 1.7: see [v2.0.0-changelog.md](v2.0.0-changelog.md).

---

## Unreleased

- **Affinity 3 memory module, part 1: the notebook.** New built-in memory module `affinity_3` (for important characters in long games; still being built, not ready for play). Each character keeps a **notebook**: every own turn, witnessed action and area event, word for word, with its `fact` / `about` marks, stamped with the session turn. The notebook is only ever added to. The prompt shows the most recent turns word for word within a token budget (`desk_budget`, 4,000 by default; recent turns get 40%), trimmed in batches so the prompt cache holds. Saved and restored through `export_state` / `restore_state`, so save, load and undo work as for other modules. Inactive characters record nothing. `MemoryRecordContext` and `Memory.record_turn` have a new optional `session_turn` (the engine fills it in for real turns). Other modules and old saves are unchanged.
- **Affinity 3, part 2: the graph.** Each `affinity_3` character now also has a graph of filed memories (`module.graph`): **dots** (people, places, things, events; characters and objects use their engine id), **memories** (one past-tense, second-person sentence with kind `did` / `saw` / `told` / `knows` / `feels`, the dots it links, the session turns it came from, importance 1-10, and for `feels` a relationship change -2..+2), and a **relationship ledger** (score = sum of the `feels` changes, -10..+10, plus a short stance per person). Everything is append-only: a newer impression `replaces` an older one, a dot update or new stance is a new entry, and the old ones are kept. Saved with the module; saves from part 1 load with an empty graph. Nothing fills the graph yet (the memory writer comes next).
- **Affinity 3, part 3: the desk.** What an `affinity_3` character sees in its prompt, top to bottom (stable parts first, for the prompt cache): **Key memories** (about 25% of the budget; most important first, at most 2 per event, further ones shown once as the event's grouped note), **Here and now** (about 35%; memories about the people present or things named in the last few turns, plus relationship lines for people present, e.g. "You like Kai (4), patient teacher: Kai waited while you found your words (+1); Kai hid the visa papers from you (-2).") and **Recent turns** word for word (about 40%). The whole desk never goes over `desk_budget`. Key memories and here-and-now are picked again only when the graph changes or someone arrives or leaves. **Fading:** old small memories leave the desk, old personal ones (`feels`, `knows`) stay much longer, and big old events fall behind recent important ones; nothing is deleted. The pick is saved, so a loaded or undone game shows the same desk. With an empty graph the desk is just the recent turns.
- **Affinity 3, part 4: the memory writer.** One background AI call turns an `affinity_3` character's unfiled notebook entries into graph entries: new places, things and events, memories (with the turns they came from and an importance from the character's point of view), relationship changes with reasons and stances, grouped event notes, and merges of duplicate places, things or events (`Graph.merge_dots`, append-only; people never merge). It runs every `writer_interval` own turns (10 by default) or as soon as unfiled notes pass `writer_trigger_tokens` (1,500 by default), so busy scenes get filed even when a character barely acts. A big pile is split into calls of at most 3,000 tokens, run one after another. Before a character's turn the engine waits for filing to finish. **Checks in code before anything is saved:** a memory must cite turns from this batch and those turns must contain something matching; unknown ids are dropped unless declared as new dots (people only if the character has met them; the character is never a dot of its own); importance and changes are clamped. **A broken reply or failed call never stops play:** the notes stay unfiled and are retried at the next interval. A character with nothing new makes no call; inactive characters make none. The writer is never told who the player is. Both settings can be passed to `create_module("affinity_3", ...)` and are saved; undo while the writer is busy drops its result. The writer is shown the character's 15 newest memories about who and what is involved ("don't save these again") and is told to fold repeats into one memory that lists all their turns; in a live test this cut memories from about 32 to 11 per character over 60 turns with recall unchanged. Replies that are almost right are handled item by item: one bad item is dropped and the rest are still filed (no half-filed batches filed twice), a lone string or object counts as a list of one, ids given as an exact name ("Kai") are matched when only one dot or person has that name, and the "does the memory match its turns" check now counts short words like "key" and word stems ("hands" / "handed").
- **Affinity 3, part 5: relationships and impressions.** The relationship score now fades: each `feels` reason counts fully for 100 session turns, then a small one (change ±1 and importance under 7) halves every 300 turns and stops counting below 10%; big reasons (change ±2 or importance 7+) never fade. Old feelings fade unless renewed, since a renewal is just a newer reason. `Graph.relationship(dot_id, now=...)` takes the session turn (without it nothing fades). The desk works scores out as of its pick, so the prompt text stays the same until the desk is picked again, and a relationship line shows only reasons that still count. Halves round the same way both ways (+2.5 gives 3, -2.5 gives -3). Impressions (`knows`) are replaced, not stacked: the writer sees each person's current impressions with their ids, and once a person has 3, a new one replaces the oldest (kept, marked replaced). A new stance still replaces the old one.
- **Affinity 3, part 6: lorebook titles and claims.** Lorebooks hold world facts; memory holds experiences. Each time the session builds an `affinity_3` character's prompt, it tells the module the titles of the lorebook entries that prompt shows (`note_lore_titles`; the entry's comment, else its first key; constant entries first, at most 40). The memory writer gets them as "lore you already know", so it records "Crystal told you about the portal" instead of restating the lore. Saved with the module. New helpers `lore_entry_title` and `seen_lore_titles` in `lorebook.matcher`. **What someone says is a claim:** a `saw` memory backed only by quoted speech on its turns (e.g. Grik says "Mira escaped!") becomes a `told` memory by that speaker; one worded as "You saw ..." is dropped rather than reworded. Narration, engine facts and the non-quoted part of witnessed lines still count as seen, and seeing someone speak is seeing them. A `told` memory with a missing or wrong `told_by` gets the speaker when only one person spoke on those turns.
- **Affinity 3, part 7: summing up, and a desk that only holds what matters.** **Consolidation:** a memory can now `cover` older ones (`GraphMemory.covers`, `Graph.covered_ids()`); covered memories stay in the graph but leave the desk, like replaced impressions, so nothing is deleted and undo still works. Only small `did` / `saw` / `told` memories (importance under 7) can be covered, so big events, feelings (the relationship ledger) and impressions always stay separate. When a person, place, thing or event has 8 or more small memories, the memory writer is shown that pile (with ids, at most 2 piles of 12 per call) and asked to write one summary that covers them, inside its normal call (no extra calls). The summary takes the covered memories' turns and must share words with them; it needs at least two memories to cover. The "memories you already have" list now shows ids. **Desk:** the default `desk_budget` is now 2,500 tokens (was 4,000), and the budgets are ceilings, not targets: key memories need importance 6+ (at most 10), here-and-now memories need a desk score of 2.5+ (at most 8), so a character with little that matters gets a short desk. In the first live cookie run, the old desk always filled 4,000 tokens and prompts were about twice Affinity 2.0's.
- **Affinity 3, part 8: less on the desk, stricter filing, people notes.** **Filed turns leave the recent turns:** once the memory writer has filed some notes, the desk's word-for-word recent turns keep only the newest 3 filed own turns (plus everything unfiled), since the memories now carry what mattered. It moves in steps when filing happens, not every turn (prompt cache); a failing writer drops nothing early. **Stricter filing:** the writer is told that talk (banter, teasing, boasting, arguing) is not a moment unless something changes because of it, with 0-2 memories typical per 10 turns of talk; in code, memories rated under 3 aren't filed and at most 5 new memories are kept per call, most important first (summaries that cover a pile don't count). **People notes:** the writer keeps one short line per person (`people_notes`, under about 25 words, replaced not stacked: "Rival baker who beat you at the cookie contest; a food snob with a good nose."), stored as the person dot's note. On the desk, each person present gets one line: their note, then the relationship tag, stance and top 2 reasons. The writer sees each person's current note so it can update it.
- **Affinity 3, part 9: old memories come back when they matter.** **Desk:** the key memories and here-and-now are now also picked again when something with memories behind it is newly named in the recent turns (a name dropping out doesn't trigger it, to keep the prompt cache steady), and a dot just named brings back its memories of importance 3+ however much they have faded. Fading still decides what shows unprompted. Before, a mention waited for the next graph change, and a faded memory couldn't come back at all. The pick saves which names it saw (`DeskPick.named`). **Writer:** besides the 15 newest related memories, it is shown the 2 most important memories about each person or thing in the notes, however old, so a big moment from long ago isn't filed again as new.
- **Fact mark on actions (item taken, door opened).** `ActionOutcome` and `TurnStep` have optional `fact` and `about`. A handler or plugin can return `ActionOutcome(..., fact=True, about=(actor_id, other_id))`, and everyone who witnesses the step gets it as a fact in their `WitnessedEvent` (about the actor when `about` is empty). No extra lines: the normal witnessed line carries the mark. `ObjectAction.fact` does the same for GM-made object actions ("Bran unlocks the cage door"), and for triggers it marks the area event they send. CLI field `fact yes|no` on `create-object` / `add-action`; saved, in snapshots and templates (only written when set), and kept on turn steps in memory saves. Emotes are never facts. Groundwork for Affinity 3.
- **Inactive (asleep) characters.** New `Agent.inactive` flag, flipped by the GM with `Session.set_agent_inactive(name_or_id, inactive=True)`. An inactive character takes no turns (`gate_agent_turn` / `run_compound_turn` refuse with `error_code` `"agent_inactive"`, so the app makes no AI call) and records nothing: no witnessed actions, no area events, so its memory module never runs. Others still see it. When it becomes active again it catches up on its area's `recent_events` from after the turn it went inactive (all of them if it started inactive), with their fact marks. Saved and loaded, in snapshots (`inactive`), in agent templates, and announced through the `agent_inactive_changed` session event. Groundwork for Affinity 3.
- **Current situation in the prompt.** A new fixed user-prompt block, `current_situation`, sits between Memory and Passive Vision. It holds short lines about the character's present state under "Current situation:", built from the live scene every time the prompt is built and **never stored in memory**, so a line disappears as soon as it stops being true. The engine adds one itself: a character who can't walk out of a small enclosed spot gets "You are shut in by the Cage door and the Iron bars; you can't walk out." (things you can act on first; hidden objects never named). Plugins add their own with `register_situation_provider(name, fn)`. Hidden when empty. Groundwork for Affinity 3.
- **Area events can carry a fact mark and who they're about.** `Session.emit_area_event(text, fact=True, about=[...])` (and `broadcast_area_event`) mark an event as an engine fact (something that certainly happened, e.g. "Goblin 3 downed Bran") and list the agents it concerns (by id or name, stored as ids). Both go into each recipient's `WitnessedEvent` (`fact`, `about`), into `Area.recent_events` (`AreaEventRecord.fact` / `.about`), into the `area_event` session event, and through save/load. Both are optional; existing memory modules ignore them, and saves without them load as before. Groundwork for Affinity 3.

---

## Recent releases

| Version | Summary |
|---------|---------|
| [2.0.2](v2.0.2-changelog.md) | Unlimited speed no longer passes through walls; no diagonal squeeze between two blocked corners; interact on a person explains what to do instead |
| [2.0.1](v2.0.1-changelog.md) | Positive interact rule; emotes read after the character's name (no more "Hilda leveled my spear"); null/missing `reasoning` no longer fails a turn |
| [2.0.0](v2.0.0-changelog.md) | Local provider; Affinity 2.0; `auto` / locked-schema structured output; fixed system + user prompt; cache-friendly memory; D&D defaults; request time limit; OpenRouter session id |
| [1.7.6](v1.7.6-changelog.md) | Emote phrasing; session-scoped delete-agent; delete-area clears contents; agent template preserve id |
| [1.7.4](v1.7.4-changelog.md) | Raise default prompt token budgets; fix LLM-failure monkeypatch test |
| [1.7.3](v1.7.3-changelog.md) | Explicit move for pathing verbs; `path_range_from_turn`; `area_event` session emit |
| [1.7.2](v1.7.2-changelog.md) | Concurrent LLM policy; affinity JSON repair; identity preamble; consolidation failure hooks |
| [1.7.1](v1.7.1-changelog.md) | Leading-dot JSON key repair; honor explicit move when it reaches interact range |
| [1.6.1](v1.6.1-changelog.md) | PyPI/tag train with Studio 1.6.1 (no engine API delta vs 1.6.0) |
| [1.6.0](v1.6.0-changelog.md) | Ruff/CI, edit+templates packages, Mermaid UML, GM-host docs |
| [1.5.2](v1.5.2-changelog.md) | Featherless provider, token budget, missing-`{` JSON repair |
| [1.5.1](v1.5.1-changelog.md) | Enabled actions, `[far]` vision, `[emote]` tagging, interact verb hints |
| [1.5.0](v1.5.0-changelog.md) | Affinity memory — relationships (-10…+10) + rolling summary |
| [1.4.2](v1.4.2-changelog.md) | ``run_named_handler`` / ``collect_prefixed_params`` (plugin follow-ups) |
| [1.4.1](v1.4.1-changelog.md) | Interaction handlers may return ``ActionOutcome`` (fail templates) |
| [1.4.0](v1.4.0-changelog.md) | Turn verb pathing (opt-in); `passive_witness_exclude_agent_ids` |
| [1.3.1](v1.3.1-changelog.md) | Area templates — export/spawn whole areas (`kind: "area"`) |
| [1.3.0](v1.3.0-changelog.md) | Scene decorations — background + sprite layers (`snapshot_version` 5) |
| [1.2.1](v1.2.1-changelog.md) | Entity templates — export/spawn objects and agents without ids or placement |
| [1.2.0](v1.2.0-changelog.md) | Session extensions, event registry, turn verbs, prompt slots, `plugin_slot` blocks |
| [1.0.0](v1.0.0-changelog.md) | Single `campaign_rpg_engine` package; no CLI; typed API only; Studio external |
| [0.7.2](v0.7.2-changelog.md) | `from __future__ import annotations` across engine for Python 3.12 |
| [0.7.1](v0.7.1-changelog.md) | Straight-line movement fix, targeted `emit_area_event`, PyPI version read |
| [0.7.0](v0.7.0-changelog.md) | Public API, typed `Session` world editing, app docs, minimal-server |
| [0.6.1](v0.6.1-changelog.md) | Pluggable interaction handlers, snapshot v4 |
| [0.6.0](v0.6.0-changelog.md) | Grid simulation, blocking, triggers, footprints, snapshot v3 |
| [0.5.0](v0.5.0-changelog.md) | Lorebooks, lorebook prompt slot |
| [0.4.6](v0.4.6-changelog.md) | Custom memory modules |
| [0.4.5](v0.4.5-changelog.md) | Full session save/load round-trip |

---

## Older releases

| Version | Doc |
|---------|-----|
| 0.4.4 | [v0.4.4-changelog.md](v0.4.4-changelog.md) |
| 0.4.3 | [v0.4.3-changelog.md](v0.4.3-changelog.md) |
| 0.4.2 | [v0.4.2-changelog.md](v0.4.2-changelog.md) |
| 0.4.1 | [v0.4.1-changelog.md](v0.4.1-changelog.md) |
| 0.4.0 | [v0.4.0-changelog.md](v0.4.0-changelog.md) |
| 0.3.2 | [v0.3.2-changelog.md](v0.3.2-changelog.md) |
| 0.3.1 | [v0.3.1-changelog.md](v0.3.1-changelog.md) |
| 0.3.0 | [v0.3.0-changelog.md](v0.3.0-changelog.md) |
| 0.2.5 | [v0.2.5-changelog.md](v0.2.5-changelog.md) |

---

## Historical readiness checklists

Pre-0.3 planning documents (superseded by changelogs for newer work):

| Doc | Era |
|-----|-----|
| [v0.2-implementation-readiness-checklist.md](v0.2-implementation-readiness-checklist.md) | V0.2 compound turns, object actions |
| [v0.1-implementation-readiness-checklist.md](v0.1-implementation-readiness-checklist.md) | V0.1 multi-agent, editing |
| [v0-implementation-readiness-checklist.md](v0-implementation-readiness-checklist.md) | Original V0 (historical) |

See also [ROADMAP.md](../ROADMAP.md).
