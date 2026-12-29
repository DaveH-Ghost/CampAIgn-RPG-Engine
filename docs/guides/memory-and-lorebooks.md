# Memory & lorebooks

Optional subsystems that shape what agents **remember** and what **world info** enters the LLM prompt.

---

## Memory modules

Each agent has a **`Memory`** instance backed by a pluggable module:

| Built-in id | Behavior |
|-------------|----------|
| `recent_turns` | Sliding window of recent turns (default) |
| `salient_turns` | Char-budget retention with salience |
| `rolling_summary` | Periodic LLM consolidation into summary + detail tail |
| `affinity` | Relationships (-10…+10) + rolling summary; parallel Call A (chronicle) / Call B (affinity deltas) each interval |
| `affinity_2` | **Affinity 2.0** (2.0 dev): like `affinity`, but relationship lines only for agents with a non-zero score or a summary; affinity updates only for agents who spoke near, acted toward, were targeted by, or were mentioned by the owner (Call B is skipped when nobody did); relationship summaries are merged instead of replaced; verbatim detail capped by `memory-budget` (default 3000 chars, newest first). Defaults: interval 10, summary max 2000, tail 2, relationship summary max 400. |
| `affinity_3` | **Affinity 3** (next release): an append-only **notebook** of what the character lived through; a **memory writer** that every 10 own turns files short memories (did / saw / told / feels) into a **graph** of people, places and things, with person notes and feelings that carry reasons; and a **desk** (default 2,500 tokens) that picks key memories, memories about the people present, and recent turns for the prompt, rebuilt only when something changes so the prompt cache holds. Optional memory search (embeddings, `OPENROUTER_EMBED_MODEL`) helps the writer avoid repeats and brings back old memories that fit the moment. Create-agent flags: `memory-desk-budget`, `memory-writer-interval`, `memory-writer-trigger`. The GM can read and fix it: `memory_overview()`, `gm_add_memory`, `gm_edit_memory`, `gm_remove_memory`, `gm_set_person_note` (also how to give starting memories). |

### Create agent with module

```python
session.create_agent(
    name="Scout",
    position=(0, 0),
    personality="Curious.",
    memory_module="salient_turns",
    memory_budget=2000,
)
```

Memory modules are **built-in only** (`recent_turns`, `salient_turns`, `rolling_summary`, `affinity`, `affinity_2`, `affinity_3`).  
Saves that reference an unknown `module_id` fail to load.

---

## Lorebooks

SillyTavern-style keyword / constant world-info entries loaded into the session.

```python
from campaign_rpg_engine import load_lorebook_from_path

session.load_lorebook_from_path("world.lorebook.json")
```

Add a **`lorebook`** block to the session prompt layout (per book id) to inject matched entries at turn time. Not in the default profile layout.

See [v0.5.0 changelog](../changelog/v0.5.0-changelog.md) and [examples/lorebook](../../examples/lorebook/).

---

## Prompt blocks

Sessions render prompts from an ordered list of blocks (slots + editable sections) instead of a single template file.

```python
from campaign_rpg_engine import default_prompt_blocks, validate_prompt_blocks

blocks = default_prompt_blocks()
err = session.set_prompt_blocks(blocks)
prompt = session.build_prompt()
```

Slot catalog and preview helpers: `prompt_block_catalog()`, `PromptBlock` type in `campaign_rpg_engine`.

GM editing UI lives in campaign-rpg-studio; apps can set blocks programmatically or ship defaults in profiles.

See [v0.4.1 changelog](../changelog/v0.4.1-changelog.md).

---

## Related

- [Compound turns](turns.md) — memory ingests turn records
- [API reference](api-reference.md) — lorebook and prompt exports
