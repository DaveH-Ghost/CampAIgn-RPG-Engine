# Compound turns

Running agent turns with **`AgentCompoundTurn`** — the structured output shape for every agent action.

---

## Turn shape

```json
{
  "reasoning": "Private thoughts for this turn (~400 chars max).",
  "move": "2,1",
  "look": "obj_sign_01",
  "say": "Hello there.",
  "to": ["agent_pip_01"],
  "tone": ["friendly"],
  "action": "interact",
  "target": "obj_chest_01",
  "verb": "open"
}
```

| Field | Type | Notes |
|-------|------|-------|
| `reasoning` | string | LLM-only; not shown to other agents |
| `move` | `"x,y"`, entity id, or `null` | Stay put when null |
| `look` | entity id or `null` | After move; updates look knowledge |
| `action` | `"interact"` \| `"emote"` \| `"verb"` \| `"listen"` \| `"none"` | Turn-ending action |
| `target` | string, list or `null` | Object id for interact; for emote, who it's aimed at (they see it; a list for several people, like `to`) or `"everyone"` (the whole area sees it); who to listen to. Only emote takes a list |
| `verb` | string or `null` | Object action name, emote past-tense phrase, or special/inventory id |
| `to` | list of agent ids (or names) or `null` | Who the `say` is spoken to; required with `say` |
| `say` | string or `null` | Words for the people in `to` (~500 chars max) |
| `tone` | list or `null` | Up to 2 of the 16 tone words (`speech.TONE_WORDS`); unknown words are dropped |

Full schema reference: [docs/schemas/README.md](../schemas/README.md).

Legacy compact keys (`move`, `look`, `say`, etc.) are normalized on import. **`speak` as action is removed** — use `say` for dialogue.

See [Say and listen](#say-and-listen) for who hears what.

**Names work as targets** (Jan 1, 2027): a `look` or `target` written as a name ("Ceramic Ball", "pip") is
swapped for its id before the turn runs; the first match in the area wins. Carried items are matched by the
plugin that owns them (the RPG plugin matches item names too).

---

## NPC turn (LLM)

```python
from campaign_rpg_engine import Session, load_profile

session = Session.from_profile(load_profile("default_compound"))

# 1. Gate (memory consolidation, etc.)
gate = session.gate_agent_turn(agent_id)
if not gate.ok:
    raise RuntimeError(gate.message)

# 2. Build prompt and call your LLM (OpenRouter / Featherless / local via engine client)
prompt = session.build_prompt(agent_id)

# 3. Parse response into AgentCompoundTurn, then run
from campaign_rpg_engine import AgentCompoundTurn

compound_turn = AgentCompoundTurn.model_validate(llm_json)
result = session.run_compound_turn(compound_turn, agent_id=agent_id)
if result.ok:
    record = result.record  # TurnRecord with steps
```

**Environment:** set `OPENROUTER_API_KEY` (and optional `OPENROUTER_MODEL`) for reference LLM clients. See root [`.env.example`](../../.env.example).

**Reference implementation:** [CampAIgn-RPG-Studio `backend/turn_runner.py`](https://github.com/DaveH-Ghost/CampAIgn-RPG-Studio/blob/main/backend/turn_runner.py).

---

## Player turn (manual)

Mark the human agent at create time:

```python
session.create_agent(
    name="Player",
    position=(0, 0),
    is_player=True,
    personality="...",
)
```

Run turns without an LLM:

```python
compound_turn = AgentCompoundTurn(
    reasoning="I'll check the sign.",
    move="1,0",
    look="obj_sign_01",
    say=None,
    action="none",
    target=None,
    verb=None,
)
result = session.run_compound_turn(compound_turn, agent_id=player.id)
```

`POST /api/turn/manual` on [CampAIgn-RPG-Studio](https://github.com/DaveH-Ghost/CampAIgn-RPG-Studio) accepts the same JSON under `"turn"`.

---

## Active agent

- `session.active_agent_id` — default for `build_prompt()` and `run_compound_turn()` when `agent_id` omitted
- `session.set_active_agent(name_or_id)` — switch who acts next
- `session.get_agent(name_or_id)` — resolve by display name or `agent_*` id

---

## Say and listen

(2.1 dev; `campaign_rpg_engine.speech`.)

- **say** is spoken to the people in `to` (agent ids or names in the same area). Only they hear the words,
  plus anyone listening to the speaker or to one of them, anywhere in the area. Others who can see the
  speaker get "Juno is talking to Pip." (witness kind `talking`, no words). A say with nobody here in `to`
  is not heard ("Nobody heard you: ...").
- **Attention:** when someone says something to another person, the two have attention on each other
  for 3 rounds (both ways), refreshed whenever either says something to the other. A line said to
  several people also links them to each other for 1 round, so a waitress's "Last orders!" to two
  tables joins them only briefly; one-to-one lines link nobody else. Besides the people in `to`, a line
  is heard by anyone with attention on the speaker **and** on someone it's said to: someone forgotten
  in `to` inside a group still hears it, but a waitress's "Can I take your order?" to table 2 doesn't
  reach table 1 (linked to her, not to table 2). An emote aimed at someone follows the same rule. Speech is about attention, not secrets (a whisper would be a separate
  feature). Attention is hidden from prompts and saved with the game.
- **"everyone"** in `to` (Dec 31, replacing the old `shout` key): the whole area hears the line, worded
  as a say ("Juno says to everyone: ..."), and nobody's attention changes. The rules invite it for
  addressing the whole room (a greeting to all, an announcement). Names listed with it win:
  `["Rurik", "everyone"]` is said to Rurik. An old reply or save with `shout` is read as a say to "everyone"
  (a say sent with it wins).
- **tone** travels with the line and every hearer sees it: `Juno says to you (teasing, sarcastic): "..."`.
  A line with no tone shows no tags.
- **listen** is an action aimed at someone who is talking (said something with say on their latest turn).
  The listener hears that person's last line at once and everything they say or hear with say until the
  listener's own next turn. Someone being spoken to may listen too (to hear what others say to the
  speaker); the line said to them isn't repeated. Others see "Amy listens to Juno." like any action (step / witness kind
  `listen`: bookkeeping like a move, which a memory module may leave out; the heard line is on the step's
  `speech`). It only appears (in passive
  vision as `  - listen (talking to Pip)` and in the locked schema) when someone in the area is talking.
- **A broken action** (Jan 1): an AI reply whose only problem is its action is asked again once like any
  bad reply; if the second one is broken the same way, its move, look and say still run, the action becomes
  `none`, and the character alone gets `(Your drink didn't happen: <reason>.)`. Manual turns still get the error.
- **The one retry:** `session.request_compound_turn(agent_id)` returns `(prompt, response)`. When the reply
  has a say with nobody here in `to`, and no other retry happened on that turn,
  it asks once more with a short note at the bottom of the prompt (the cached system message is unchanged).
  Apps that call `build_prompt` + `get_compound_turn` themselves get no speech retry.
- State: `session.speech` (`SpeechState`: who is talking, who listens to whom), saved with the game (older
  saves load with nobody talking) and cleared for a deleted agent.

## World clock and rounds

Game time lives in `session.world_clock` (a `WorldClock`): always a 24-hour day, counted from Day 1, 00:00.
It is **off by default**, so existing games keep their prompts unchanged.

- **Rounds (the repeat rule):** the engine has no turn order, so a round ends when an agent that already acted
  this round acts again. Five agents taking turns: turn six starts round two (like an initiative order
  wrapping). The GM running only two agents: a round is two turns. Inactive agents never act, so they never
  hold a round open. Rounds are counted even while the clock is off; time only moves while it's on.
- When a round ends, the clock moves forward by `seconds_per_round` (default 5 minutes) and the session emits
  `round_ended` with `round` (the round that ended) and `clock_seconds`.
- **What agents see:** with the clock on, the first current-situation line is the time of that agent's turn,
  e.g. `It is Day 2, 9:40 AM (morning).` (an agent that already acted this round sees the next round's time).
- **GM tools:** `session.set_world_clock(enabled=, day=, hour=, minute=, seconds_per_round=)` (any subset;
  nothing changes if a value is bad, `error_code="world-clock"`) and `session.skip_world_clock(seconds)`
  (forward only, "the next morning").
- Saved with the game (`world_clock` in the save; older saves load with it off), so undo winds it back. The GM
  snapshot has `world_clock` with a `text` field.

---

## Actions that take time

(Jan 1, 2027; `campaign_rpg_engine.busy`.) An object action has `rounds` (default 1: happens on the turn
it's used, as every action did before). With 2 or more, using it makes the character **busy**:

- The turn it starts is round 1: "You start to make latte (Espresso Machine); it takes 3 rounds, about
  15 minutes." Others see "Juno starts to make latte (Espresso Machine)." The action's own result
  doesn't happen yet.
- Each of the character's later turns is one more round ("You keep at it: ... (2 of 3 rounds)."; with the world clock on, result lines say game time instead, "(about 5 minutes left)", since they go into memory).
  Each character acts once per round, so its own turns match the world clock.
- The busy character still gets a full turn every round and is **held in place**: it can talk, look,
  emote, listen and use anything within reach (sip a drink while the latte brews). Moving, reaching
  for something out of range (including verbs that would walk it over) and starting a *different*
  timed action are refused with a note, and the action keeps going. Repeating the same action just
  carries on.
- To quit early it uses the **`stop`** verb ("You stop: ...; it isn't done."). The verb is registered
  the first time anyone is busy, so games without timed actions keep their prompt. Code can call
  `busy.stop_busy(agent, area)` (a handler ending it, sleep).
- At the end of the last round the action runs for real: its handler, result and passive text, like a
  1-round action. Checks inside the handler (skills, items) happen then.
- Current situation shows "You're busy: make latte (Espresso Machine), 2 more rounds to finish. ..." and
  passive vision lists the action as `make_latte (range 1, 3 rounds)`.
- `Agent.busy` holds the action in progress and is saved with the game, so undo keeps it.
- Set it with `rounds N` on `add-action` / `create-object`, or `"rounds"` in a saved action.

## Group actions

An object action with `people` 2 or more needs several characters
(`campaign_rpg_engine.group`). The first to use it gets ready and waits ("waiting
for 1 more"); others join by using the same action, up to `max_people` (0 = no
limit). Once enough are there, the `rounds` countdown starts on the shared round
count, so it ends for everyone together: on the first member's turn in the last
round the action runs once. With `rounds` 1 it runs as soon as the last person
joins.

- Members are busy: talking, looking, emoting and listening keep them in; moving
  or another action means they give up. Below `people`, the countdown stops and
  it waits again. The first one can give up while waiting.
- `{actor}` in the action's texts names everyone ("Bram and Ivy lift the tree").
  Handlers can call `group_members(agent)` to get them (team rolls, contests).
- Vision shows "needs 2 people", "Bram waiting for 1 more, join", "full: ...".
- Saved on each member's `Agent.busy` (`group`, `start_round`), so undo keeps it.

## Sleep and wake

(Jan 1, 2027; `campaign_rpg_engine.sleep`.) `put_to_sleep(session, agent, rounds=N)` or
`until_seconds=S` (a clock time; needs the world clock on) makes a character **inactive** until it wakes:
no turns, no AI calls, nothing recorded, like any inactive character. A busy action stops.

- It wakes by itself when a round ends after its rounds are up, or when the GM's clock change reaches its
  time, and catches up on the area's events like any inactive character waking.
- Others see `  - wake (asleep)` under it in passive vision and can use the `wake` verb on it (range 1,
  walking closer first): "You wake Marco." / "Juno wakes Marco."
- The `wake` verb is registered the first time someone falls asleep (or a save with a sleeper loads),
  so games where nobody sleeps keep their prompt and cache unchanged.
- `Agent.asleep` (`until_round` or `until_seconds`) is saved with the game.
- Apps start sleep from an object action handler (Studio: `sleep`).

## Movement notes

- **`move_speed`** on agents enables Chebyshev pathing toward the target tile or entity
- **`interact`** action can path toward the object (replaces explicit move that turn)
- Turn verbs may opt into the same pathing via `path_range` / `path_range_from_turn` + `path_target_from_turn` on `register_turn_verb` (explicit move is honored when already in range, like interact)
- Objects **block movement** by default; exceptions via `movement_exceptions`

Details: [v0.6.0 changelog](../changelog/v0.6.0-changelog.md).

---

## Related

- [Overview](overview.md)
- [Persistence & snapshots](persistence.md) — `snapshot()` after a turn
