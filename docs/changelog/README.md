# Changelog & version history

Release notes and historical implementation checklists for CampAIgn-RPG-Engine.

**Current:** [v1.7.6-changelog.md](v1.7.6-changelog.md) — joint release with Studio 1.7.6 (emote phrasing, delete rules, agent template ids).

---

## Unreleased (2.0 dev)

### Changed

- Movement is explained in the prompt. The move rule now says you walk to the target before look/speak/action, so you can move to an object and interact with it in the same turn. The per-agent move block says "You have no move limit: moving to an entity id takes you all the way there this turn" when `move_speed` is unset, and with a speed it adds that a farther target is approached as far as the speed allows. The JSON output samples use `obj_* | agent_*` placeholders instead of `obj_ball_01`, which is not in most scenes; placeholders also keep the system message identical when objects change (cache-friendly). Found in the cookie scene: with the old wording DeepSeek V4 Flash's Grixa never moved in one 11-turn game (she planned "move 5 ft south" but thought move could not take a direction and invented a 5 ft step limit).

- AI requests now have a time limit. `LLM_REQUEST_TIMEOUT` (seconds) defaults to 90 for OpenRouter and Featherless and 300 for the local provider (slow hardware); `0` / `off` means no limit. The OpenAI client also retries only once (`max_retries=1`, was the library default 2). Before, the library default of 10 minutes per try applied, so a request a provider left hanging froze a game for 10-25+ minutes (seen twice in six DeepSeek test games). A timeout now raises the new `LLMTimeoutError` (a `RuntimeError`, `ERROR_CODE = "llm_request_timeout"`) with a plain message, so Studio shows it as a failed turn. New: `get_llm_request_timeout()`, `LLMTimeoutError`.

- Structured output has a new default, `auto`: plain JSON mode for OpenRouter and Featherless, the per-turn locked schema for the local provider. `LLM_FORCE_JSON` unset, blank, `auto` or `default` all mean auto. Reason: in a DeepSeek A/B on OpenRouter (2 games per mode) the locked schema caused 2 cut-off replies (turns lost) vs 0 with plain JSON, and DeepInfra counts the schema as ~1,850 prompt tokens placed before the messages (about 45% more prompt tokens, 16% vs 29% cached). Small local models still need the schema to stay on valid actions. Explicit modes behave as before. `get_llm_force_json()` still returns the effective mode (`auto` resolved for the active provider); the new `get_llm_force_json_setting()` returns the setting as chosen (`auto` included); `FORCE_JSON_MODES` now starts with `auto`. New: `auto_force_json_mode()`.

- Full-detail memory cutoffs move in batches of 3 turns (`DETAIL_WINDOW_STEP`, `detail_window_start()`). Reasoning lines (newest 3 turns) and the all-steps view of recent turns (`recency_floor` in `salient_turns` / `affinity_2`) used to move forward one turn every turn, so older memory text changed on almost every turn and broke prompt caching. Now at least the newest N turns keep full detail and the cutoff jumps every 3rd turn (so up to N + 2 turns can show it). Offline 30-round prompt diff of the cookie scene: older memory changed on 25 of 58 turns (Recent turns, was 53) and 35 of 58 (Affinity 2.0, was 55).

- `affinity_2` default max summary length is 2000 characters (was 4000). The prompt still asks for 800-1200; real summaries ran ~1,500, so 2000 leaves headroom while stopping runaway growth. Not 1200, because the cap cuts the end of the summary, which is the "Recently:" part. Existing agents keep their saved value.

- Prompt caching pass (offline turn-by-turn prompt diff of the cookie scene, 30 rounds):
  - `recent_turns` trims in batches: when the window overflows it drops back to about two thirds of it at once (`trim_target(window)`; window 10 keeps 7), so the start of memory only changes every 4th turn instead of every turn. Memory never shows more than `window` turns.
  - `affinity_2` detail buffer trims in batches too: the cut point (`detail_start_turn`, saved in snapshots) only moves when the shown detail passes `char_budget`, then cuts whole turns until it fits in about two thirds of the budget. In the diff the start of memory changed every ~6 turns instead of every turn once full. Render blocks now carry `turn_number`; new `blocks_text_cost()` helper.
  - `affinity_2` renders Summary, turn detail, then Relationships (was Relationships first). Relationship lines depend on who is present or mentioned, so a change now only affects the end of memory. The legacy `affinity` module is unchanged.
  - Passive Vision no longer repeats "Detail marked [?] can be examined with look." every turn; the system rules already explain `[?]`. `PASSIVE_VISION_LOOK_RULE` stays for API compatibility.
  - Witness lines drop the "(Name at (x, y))" suffix when the event text already contains that position (e.g. "Grixa moves to (4, 0).").
  - Still open (by design for now): Reasoning drops off turns older than the newest 3, and `affinity_2` drops your own move/look lines older than the newest 2; summaries rewrite memory every `summary_interval` turns.

- OpenRouter requests now send an `x-session-id` header so OpenRouter's sticky routing keeps a game on one provider and reuses its prompt cache. Without it, stickiness is keyed on the first system + user message, and the user message (memory, vision) changes every turn, so requests bounced between providers (e.g. Cohere / DeepInfra for DeepSeek) and mostly missed the cache. Providers are not filtered and fallbacks still work (no `provider` routing is sent; `provider.order` would also disable stickiness). One random id (`campaign-<hex>`) per process by default; `set_llm_session_id(id)` sets one (max 256 chars), `None` makes a new one, `""` sends none. Featherless and local: not sent.

- Memory witness headings no longer change between turns. Events seen after your own turn N are labeled "After turn N, you observed:" both while pending and once your next turn is stored (previously "Since turn N" became "Before turn N+1"), and events before your first turn stay "You observed:". This keeps the memory text an unchanged prefix from one turn to the next, so prompt prefix caching is no longer broken by the heading. Applies to recent_turns, salient_turns, rolling_summary, affinity and affinity_2 detail sections and the summary batch text. Note: older turns still drop their Reasoning line once they leave the newest 3 (REASONING_WINDOW), which also changes earlier memory text. New helpers `witness_heading()` / `previous_turn_number()` in `memory_modules.formatting`; "after" added to reserved mention names. Tests in test_multi_agent.py now patch the package-level `get_compound_turn` so they no longer need an API key.

- New `LLM_REASONING` setting for OpenRouter reasoning models (e.g. `deepseek/deepseek-v4-flash`, which reasons at "high" effort by default and can spend thousands of hidden completion tokens per turn). `default` (also unset, blank or unknown) sends nothing and keeps the provider default; `off` (alias `none`) sends `reasoning: {"effort": "none"}`; `low`, `medium`, `high` and `xhigh` send that effort. It is sent best-effort as `extra_body` on both structured turns and text completions, only for the OpenRouter provider; Featherless and local servers never get it. No provider routing or `require_parameters` is added, so providers are never filtered. New: `get_llm_reasoning()`, `set_llm_reasoning()`, `llm.client.normalize_llm_reasoning()`, `llm.client.build_reasoning_extra_body()`.
- `LLMResponse` now carries `reasoning_tokens` (`usage.completion_tokens_details.reasoning_tokens`) and `cached_tokens` (`usage.prompt_tokens_details.cached_tokens`), or `None` when the provider does not report them.

- Turn prompts are now two chat messages in a fixed order instead of one user message with a configurable block order. **System** (identical every turn; generic world text first so different agents share a cached prefix, then per-agent text): grid/world rules, compound turn rules, move range, JSON output format, lorebook constant entries, room, character. **User** (changes every turn): lorebook keyword-triggered entries, memory, enabled plugin slots, passive vision. No example turns are added (few-shots stay opt-in via `include_examples`, off by default, and go in the user message).
  - `Session.build_prompt()` still returns one string (system + blank line + user) for logs, token estimates and existing callers, and remembers the split for that exact string (like the locked schema), so `get_compound_turn(prompt)` sends `[system, user]` on every provider (local, OpenRouter, Featherless). Featherless still gets plain JSON mode; no provider filtering. New: `Session.build_prompt_messages()`, `PromptMessages` (`system`, `user`, `combined()`, `to_chat_messages()`, `format_labeled()`), `render_prompt_messages()`, `llm.client.build_chat_messages()` / `remember_prompt_messages()` / `lookup_prompt_messages()`. `get_compound_turn` / `get_structured_turn` also accept a `PromptMessages`. The input-limit check counts both messages. Strings not built by a session (e.g. summary prompts) are still sent as one user message.
  - Block order is no longer configurable. `set_prompt_blocks()` / snapshots map any saved layout onto the fixed one (`canonicalize_prompt_blocks()`): edited section text, slot options and plugin slots are kept; a custom order, old `text` blocks and old per-book `lorebook` slots are ignored with a one-line warning log. Old saves load without errors; a layout equal to the default is stored as "default". `prompt_block_catalog()` now only offers `plugin_slot` as addable and adds `fixed_layout` / `section_defaults`.
  - Lorebooks: new fixed `lorebook_constant` (system) and `lorebook_triggered` (user) blocks render every loaded lorebook automatically (`split_lorebook_entries()` takes constant entries first, so the system text never depends on the scan corpus). With no lorebook loaded or nothing matched, the block and its heading are left out entirely. Each entry appears once.
  - `[far]` is explained once, in the static rules bullet; the duplicate line at the top of passive vision was removed (`PASSIVE_VISION_FAR_RULE` stays exported).
  - The `verb` action (rules bullet, `"verb"` action option, `special/inventory id` verb hint) is hidden when no turn verbs are registered, using the same source as the locked schema (new `llm.turn_schema.available_turn_verbs()`). The registry is process-wide, so the system message stays identical across agents and turns.

- The locked per-turn schema is now the default structured-output mode: when neither `LLM_FORCE_JSON` nor the older `LOCAL_LLM_FORCE_JSON` alias is set, or both are blank, `get_llm_force_json()` returns `json_schema` (previously `off`, plain JSON mode). Explicit `off` (also `0`/`false`/`no`/`none`) and `json` still select plain JSON mode, the alias still works and still wins when `LLM_FORCE_JSON` is unset or blank, and unknown values still mean `off`. Local servers and OpenRouter now send the per-turn locked-verb schema by default (OpenRouter wrapped as `{turn: ...}` with `strict: true`, best-effort, no provider routing or `require_parameters`); Featherless still always gets plain JSON mode. There is no automatic fallback to plain JSON mode if a server or model rejects `json_schema`; set `LLM_FORCE_JSON=off` in that case. New constant `FORCE_JSON_DEFAULT`.

- Provider-agnostic structured-output setting `LLM_FORCE_JSON` with values `off` (default), `json`, `json_schema` (per-turn locked-verb schema) and `json_schema_static` (old static `AgentCompoundTurn` schema); the same aliases as before are accepted (`1`/`true`/`on`/`yes`/`schema`, `json_object`, `static_schema`/`static`). `LOCAL_LLM_FORCE_JSON` still works as a backward-compatible alias and is only read when `LLM_FORCE_JSON` is unset or blank. New API: `get_llm_force_json()` (canonical mode) and `set_llm_force_json(mode)` (writes the canonical value to `LLM_FORCE_JSON`, raises `ValueError` for unknown values), exported from `campaign_rpg_engine`.
  - What each provider sends for structured turns: `off` and `json` send `{"type": "json_object"}` on local, OpenRouter and Featherless (unchanged). `json_schema` / `json_schema_static` on local send the schema exactly as before (no wrapper). On OpenRouter they send `response_format: {type: "json_schema", json_schema: {name, strict, schema}}`. Featherless always gets plain JSON mode, because it documents JSON mode but not json_schema support, and an unsupported `response_format` could make calls fail.
  - OpenRouter wrapper: the locked-verb schema has an `anyOf` root, which OpenAI-style strict mode rejects, so the schema is wrapped as `{"type": "object", "properties": {"turn": <schema>}, "required": ["turn"], "additionalProperties": false}`. Single-value `const` entries (action and interact target) are rewritten as one-value `enum`, which means the same thing and is supported everywhere. The locked schema is strict-compatible, so it is sent with `strict: true`. The static Pydantic schema is not strict-compatible (only `reasoning` and `action` are required, and it has no `additionalProperties: false`), so it is wrapped the same way but sent with `strict: false` instead of changing its shape. The reply is unwrapped when it is exactly `{"turn": {...}}`; a flat turn from a provider that ignored the schema still parses. Best-effort only: no `provider` routing, ordering or `require_parameters` is ever set, so providers are never filtered.
  - `Session.build_prompt` now also remembers the per-turn schema for OpenRouter in `json_schema` mode (previously local only), so Studio and scripts pick it up unchanged.
- Per-target locked verbs for `LOCAL_LLM_FORCE_JSON=json_schema` (local provider): the structured-output schema is now built each turn from the acting agent's vision instead of the static `AgentCompoundTurn` schema, so grammar-constrained decoding only allows real target/verb pairs. The root is an `anyOf` of turn variants sharing the same flat keys (`reasoning, move, look, action, target, verb, say`, all required and nullable, `additionalProperties: false`): one `interact` variant per visible object with enabled actions (`target` is `const` the object id, `verb` an `enum` of its action names, e.g. `obj_cookie_03 -> ["eat"]`), plus the escape hatches `emote` (free verb, free-text or null target, as the engine accepts), `verb` (registered turn verbs only, when any exist) and `none`. `look` is an enum of visible ids or null; `move` and `say` stay free strings or null. Single source of truth: interact pairs come from the new `actions.interact.validate_interact_request`, the exact gate `interact_phases` now runs, via `get_valid_interact_targets`; `look` uses `get_visible_look_target_ids` (what `perform_look` checks) and `verb` the turn-verb registry. So hidden objects, disabled/trigger actions, deleted objects (an eaten cookie is gone next turn) and other agents are excluded exactly when the engine rejects them, and nothing the engine accepts is missing. Parity tests brute-force every target/verb candidate in the default scene, the cookie contest scene and a synthetic scene (multi-action object, hidden object, several agents, a registered special/inventory verb) and fail if the schema blocks anything the engine accepts or allows anything it rejects. `[far]` actions stay in the enum because interact still walks the agent closer (matching the prompt rules), and `move` is always available. Only `type`, `enum`, `const`, `anyOf`, `required` and `additionalProperties` are used. Engine validation is unchanged and remains the safety net; prompt wording is unchanged.
  - `Session.build_prompt` remembers the per-turn schema for that prompt (only when the mode is active), so existing `get_compound_turn(prompt)` callers (Studio, scripts) get it with no changes. `get_compound_turn` / `get_structured_turn` also take an explicit `response_schema=`.
  - Fallback: if the schema can't be built (or the prompt wasn't built by a session) the static `AgentCompoundTurn` schema is sent as before.
  - Reusable builder: `campaign_rpg_engine.llm.turn_schema.build_locked_turn_schema(agent, area)` and `Session.build_turn_response_schema(agent_id)` (for the separate OpenRouter item; OpenRouter/Featherless still get plain JSON mode and no provider filtering). Note OpenAI strict mode needs an object root, so that item will need a wrapper.
  - `LOCAL_LLM_FORCE_JSON=json_schema_static` (also `static_schema`, `static`) keeps the old static schema for A/B runs.

- Default prompt layout reordered for prefix caching (static content first, per-turn content last): grid description, compound rules, move instructions, JSON output format, area description, character, memory, passive vision. Previously: character, passive vision, grid description, rules, area description, move instructions, memory, output format. Wording is unchanged. The same order is used in `profiles/default_compound/template.txt`. Sessions with a saved custom block order keep that order exactly; Studio's prompt editor lists blocks in whatever order the session has, so it shows the new default and can still reorder every block. Still a single user message (no system message). Spatial mode default was full coordinates at that point (changed below).

- New sessions now default to D&D style: coordinate mode `relative` ("Relative (entity ids and bearings)") with vision units `ft` at 5 ft per tile. Passive vision reads like "Wooden Sign (obj_sign_01), South of you, 15 ft away", action ranges like "kick (range 5 ft)", and the grid line says "Each tile is 5 ft." Switch back any time with `session.set_coordinate_mode("full")` or Studio's Prompt coordinates dropdown; units stay editable. The default scene content (Explorer, ball, sign) is unchanged.
- Saves and snapshots load with the coordinate mode and units they recorded. Saves written before those fields existed have no `coordinate_mode` / `vision_units` keys and keep their old behavior (full coordinates, no units) instead of picking up the new defaults. A saved relative-mode session with units cleared still loads with units cleared (no automatic ft fallback), so bearings stay hidden there as before.

### Added

- New `local` LLM provider for OpenAI-compatible servers running on your own machine (Ollama, LM Studio, llama.cpp, vLLM, ...). Select it with `LLM_PROVIDER=local` (`LLM_PROVIDER=ollama` is accepted as an alias).
- `LOCAL_LLM_BASE_URL` sets the server base URL (default `http://localhost:11434/v1`, Ollama's default).
- `LOCAL_LLM_API_KEY` is optional (default `local`; Ollama ignores it, the OpenAI SDK just needs a non-empty key).
- `LOCAL_LLM_MODEL` is required for the local provider (no default, since local model names vary); a clear error is raised if it is missing.
- Tests for the local provider with a mocked client (no network).
- Opt-in schema-constrained JSON output for the `local` provider: set `LOCAL_LLM_FORCE_JSON=json_schema` (also `1`, `true`, `on`, `yes`, `schema`) to send the turn schema (`AgentCompoundTurn`, with the `action` enum) as `response_format: {type: json_schema}`; `LOCAL_LLM_FORCE_JSON=json` keeps plain JSON mode. Off by default, and ignored by OpenRouter and Featherless, so existing behavior is unchanged.
- New `affinity_2` memory module (display name "Affinity 2.0"), a subclass of `affinity`; the original `affinity` module is unchanged:
  - Relationship lines only for agents with a non-zero score or a relationship summary (present or mentioned); no "don't really have much of an opinion" filler for strangers. Score-0 agents with a summary render as "Neutral toward NAME (0): ...".
  - Verbatim detail buffer capped by `memory-budget` (default 3000 chars, 200–8000), newest blocks first with older turns step-trimmed; reuses the salient_turns block helpers.
  - Affinity update candidates are only agents who spoke in the owner's presence, acted toward the owner, were targeted by the owner, or were mentioned; co-presence alone no longer counts.
  - Call B (affinity deltas) is skipped when no candidate interacted in the window; Call A (rolling summary) still runs.
  - Relationship summaries are merged with the prior summary (keep important facts, add new ones) instead of fully replaced; relationship summary cap 400 chars.
  - `render()` no longer writes state; directory updates moved to record/observe paths, and state access is guarded by a lock so background consolidation cannot race the prompt render.
  - Honors the concurrent LLM calls setting and saves/restores its extra fields (`char_budget`, `recency_floor`, `owner_name`).
  - Defaults: summary interval 10, summary max 4000 chars, detail tail 2.
  - Create-agent flags: `memory affinity_2 [memory-budget N] [memory-summary-interval N] [memory-summary-max N] [memory-summary-tail N]`.
- `build_affinity_update_prompt` / `generate_affinity_updates` accept `merge_summaries` (default `False`, unchanged prompt).
- Affinity 2.0 (`affinity_2`) relationship summaries are now written in second person addressing the owner ("You ate a plain cookie while the Explorer watched") instead of third person ("Grixa ate..."); when merging, the update prompt also asks the model to rewrite any prior third-person facts into second person. `build_affinity_update_prompt` / `generate_affinity_updates` take `second_person=False` by default, so the original `affinity` prompt is unchanged.
- Affinity 2.0 (`affinity_2`) fixes:
  - Call B candidates are now every agent who acted in the window (structured witness `actor_id`), every agent the owner targeted (structured step `target`), and every known agent named in the window; the model decides who actually interacted. Silent co-present agents are still excluded.
  - The rolling summary prompt (Call A) is fact-focused: lasting facts only, no grid coordinates or moment-to-moment positions, formatted as a "Key facts:" bullet list plus a "Recently:" paragraph, aiming for about 800-1200 characters. The max cap stays configurable (`memory-summary-max`). Opt-in `fact_focused` flag; the default summary prompt is unchanged.
  - Affinity scoring is stakes-aware and less forgiving: the update prompt weighs the owner's personality and stakes (wins, losses, goals, rivalry), and deltas may be -2..+2 for big events (still clamped to -10..10; +/-2 at +/-9 becomes +/-1). Opt-in `stakes_aware` flag; the default prompt and parser are unchanged.
- Emotes: `at <target>` is no longer appended when the emote text already names the target (case-insensitive whole-word check), fixing lines like "pointed accusingly at the Explorer at Explorer".
- Emotes: fixed doubled prepositions like "shook a finger at at Explorer". When the emote text already ends with a preposition (at, to, toward, towards, with, on, for; case-insensitive, trailing punctuation ignored), only the target is appended. The target is also no longer appended when the emote text names the target by its id. Other emotes keep the existing `at <target>` format.

### Changed

- salient_turns block building and budget selection moved into reusable module-level helpers (`build_render_blocks`, `select_blocks_for_budget` with an optional `newest_first` mode, `render_selected_blocks`); no behavior change.
- Rolling summary / affinity consolidation split into overridable hooks (`_ingest_own_turn`, `_build_consolidation_snapshot`, `_start_consolidation`, `_candidates_from_ids`, `_affinity_generator_options`); no behavior change.

---

## Recent releases

| Version | Summary |
|---------|---------|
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
