# Roadmap: everything before Chronicle can start (Dec 30, 2026)

Details of each feature: `prerequisites.md`. Each step: engine + tests, Studio (GM and player), docs and
changelog, check in Studio, one commit per change, ask before pushing.

## 1. World clock (+ inactive turns) — done Dec 30 (Engine 5816542, Studio 82ca62f; pushed Dec 30)
- [x] Game time in the session: day number + time of day, always 24 hours (off by default)
- [x] Rounds by the **repeat rule** (Dave's pick): a round ends when someone who already acted this round acts
      again, so free play never gets stuck; the clock moves forward by the GM's time per round (default 5 min)
- [x] Inactive characters never hold a round open (they never act; initiative already skips them)
- [x] A `round_ended` event for memory modules (Chronicle closes each memory on it); rounds are counted even
      while the clock is off
- [x] Saved with the game; undo winds it back
- [x] Characters see the time of their turn in Current Situation ("It is Day 2, 9:40 AM (morning).")
- [x] Studio: time on the initiative bar, **Clock…** settings (on/off, day, time, minutes per round, skip
      ahead); players see the time in `/play/generic`

## 2. Speech rework — done Dec 30 (Engine 72e3836, Studio d672f8c); follow-ups Dec 31, all pushed
- [x] shout = whole area; say needs targets (`to`); only targets (and listeners) hear the words
- [x] Bystanders who can see the speaker get "<A> is talking to <B>." (no words). It's a witness of kind
      `talking`: today's memory modules still store it like a move line; Chronicle leaves it out (M3)
- [x] listen: a normal action on someone talking; gets their last line and everything after (said or
      heard with say); stops on the listener's next turn; anywhere in the same area; others see
      "Amy listens to Pip." (kind `listen`: left out of memory like a move, Dave Dec 30; the words heard
      go in). The person spoken to may listen too (hears what others say to the speaker; the line said to
      them is not repeated; Dave Dec 30)
- [x] Attention (Dave, Dec 30): saying something to someone gives both attention for 3 rounds
      (refreshed when either speaks to the other); each hears all the other says. Fixes names left out of `to`
- [x] A say with no target (or say + shout): asked again once with a short line at the bottom of the prompt
      (`Session.request_compound_turn`); in live checks the model used `to` right the first time
- [x] Speech keys come before `action` in the reply (cafe test, DeepSeek: with `action` first it wrote
      `"action": "say"` on 2 of 16 turns; the old template also had say above action)
- [x] Speech tags: `tone` up to 2 of the 16; everyone sees them; they go into memory with the line. A
      `feel` (positive/neutral/negative) was tried and dropped Dec 30: it added nothing tone didn't say
- [x] Existing memory modules (recent_turns, Affinity 2.0) only receive what the character heard
- [x] Studio: Shout toggle, To picker (default: last spoken to), folded tone pickers, Listen in the
      right-click menu, same fields in the GM's manual turn form (docs/handlers.md not needed: speech
      isn't an object handler)
- [x] Midway's planted (and dry-run) lines are said to everyone else in the scene
- Cost: the cached rules grew by about 110 tokens (default prompt budget 750 -> 800)
- [x] Dec 31: group lines link the group; shout replaced by "everyone" in `to`; emotes seen by the
      conversation (target "everyone" for the room); a line follows its listeners' conversation (waitress
      fix); group links last 1 round; emote "my" -> "their"; used-up items say so; turn reply cap 2,000;
      JSON reasoning field switch (kept on: it helps the game without costing time)

## 3. Actions that take time — done Jan 1 (all pushed Jan 1)
- [x] Durations in rounds (1 = instant, every existing action); time shown is math from the clock
- [x] Busy state, **new rules (Dave, Jan 1)**: busy only holds the character in place. It can talk
      and use anything in reach (sipping a beer mid-darts); walking away, out-of-reach targets and
      starting a *different* timed or group action are refused with a note; repeating the same action
      carries on ("a kid mashing A"). Quit early with the `stop` verb (player: **Stop it** button) or
      the `stop_busy` handler (yours or everyone's, e.g. a fire bell). Shown in Current Situation
- [x] Sleep: Studio `sleep` handler (sleep_rounds or until HH:MM); inactive; others get `wake`;
      catch-up on waking
- [x] Saved with the game; undo keeps an action in progress
- [x] Studio: Rounds field on object actions; busy line for GM and player; Wake in the player menu
- [x] Extra (Dave): **group actions**: People needed / Most people on an action; the first waits, others
      join, the shared countdown starts when the slots fill; handlers run once at the finish
      (`{actor}` = everyone). RPG handlers `group_check` (rolls added vs a DC, e.g. lift a tree) and
      `group_contest` (highest roll wins, e.g. darts)
- [x] Extra (Dave): **Auto** toggle plays the round, waits for players, Stop on GM and player side
- Live checks: tavern pours finish on round 3, maids talk while pouring; tavern darts (3 rounds, DEX
  contest) with the room reacting, Aldric sips his ale mid-game and stays in; tree rescue (lift needs 2,
  STR vs DC 24) fails once, then frees the villager
- Not done: durations on carried-item actions (RPG plugin); per-player contest result lines; add if a
  scene needs them
- **Decided Jan 1 (Dave):** a busy character gets a full AI turn every round (it can talk); only
  things that make it inactive (sleep, nap) skip turns until it wakes

## Extras (Jan 1, not on the original list; all pushed)
- [x] **Provider menu** in GM Settings (OpenRouter): every provider for the model, sorted by per-token
      price (input mixed with the cache-read price at the GM's cache %, then output); quantization and
      uptime shown; a pick puts that provider first with fallbacks on, saved per model; default "Let
      OpenRouter choose". Turn results record which provider answered (Engine 4e34a55/2b1c254, Studio
      ebde637/5990391)
- [x] **Bound** condition (RPG): between rooted and stunned, can only talk, emote, look and listen;
      untie / untie_agent free it. Used for the goblin captive and the villager under the tree
      (Studio 5cc34b2)
- Test scenes: goblin cave Mira bound, tunnel exit to a hillside area; new `goblin_rescue.py` runner
  (prints area events; `--gm-surrender`) and a 1 HP leader scene (leader surrenders, hands Bran the key)

## 4. Test scenes follow the features (`tests.md`) — done Jan 1
- [x] Midway sets the clock: each scene's "Day N, part of day." prefix sets the game clock (8:00,
      10:00, 14:00, 19:00, 23:30) and is cut from the narration characters get
- [x] New questions (Midway, 6 more; 36 scored in all):
      - time: Juno "Where were you on the evening of Day 3?" (hoverpark); Pip "Who came in wearing cat ears
        on the afternoon of Day 3?" (Juno)
      - not spoken to: Tomas tells only Pip his shop plan on the first turn of the day 2 café scene
        (later, a line to one person in a linked group reaches the group); Pip knows it, Praxis must not
      - asleep: Juno falls asleep on day 4 night; Marco tells her about a transfer offer; Marco knows it,
        Juno must not (catch-up on waking covers area events, not speech)
      - "not told" answers are scored like made-up ones (right = they say they don't know) and marked
        "(wasn't told)" in the report
- [x] Café equipment durations: kitchen orders (omurice, fries) take 2 rounds; drinks and pastries stay
      instant. Puzzle (10:00) and café (9:00) start with the clock on
- Dry runs: all three scenes play; dry memory check: Juno lacks the transfer, Praxis/Juno/Ottilie lack
  the secret (they see "Tomas is talking to Pip"), Pip has it
- [x] Made-up and not-told questions reported beside the memory score, not in it (Dave, Jan 1). The Dec 29
      baseline rescored this way: 73/84 = 86.9% memory; never happened 15/18 said so

## Pre-Chronicle check (Jan 1)
- Went through `prerequisites.md` and `open-questions.md` against what's built. Three gaps, settled with Dave:
  - Memory entries stamped with game time: **Chronicle's job** (it reads the clock as entries arrive), not the engine's
  - Timed action results that go into memory say game time ("about 15 minutes") with the clock on;
    Current Situation and vision keep rounds (engine 7d36a3a)
  - Emotes aimed at several people: target can be a list, like `to` (engine cbbd699, Studio player label)

## 5. Re-run the Affinity 2.0 baseline on the new scenes — done Jan 1
- [x] 3 runs: **87/105 = 82.9%** (puzzle 15/18, café 10/12, Midway 62/75); beside the score: never
      happened 16/18, wasn't told 9/9. This is what Chronicle is compared against
      (`test_scenarios/chronicle_results/score_affinity_2_20261231_160818.md`)
- Midway misses: "Where were you on the evening of Day 3?" 6/6 wrong (Juno mixes up the days), Pip's
  "cat ears on the afternoon of Day 3" 3/6, Praxis's "why turned down" 2/6, race number 1, badge 1. The
  time questions are the biggest gap: Affinity 2.0 doesn't know which day something happened
- Test fixes found on the way: café's scripted lines had no listeners since the speech rework (crashed
  all 3 runs); the day 4 transfer questions were also asked on day 3 (now last checkpoint only); a
  blank reply (nobody to say it to on the bench) is scored on the character's thought
- Cost: $0.58 with the failed first attempt ($0.28 the good run); ~1.5 s per AI turn

## 6. Paperwork (any time before Chronicle)
- [x] Re-confirm the carried-over requirements (Jan 1)
- [x] Answer open questions 2, 3, 4, 6 and 7 (Jan 1; see `open-questions.md`)

## 7. Small loose ends (optional; none block Chronicle)
- [x] Encourage "everyone" (Jan 1: inviting wording; names listed with it win)
- [x] Keep the say when the action is broken (after the one retry)
- [x] Join `reasoning` sent as a list
- [x] Tavern front door description: "walk to it to leave"
- [x] Studio GM panel: a speech draft per character

## Then: start Chronicle
Design is in `requirements.md` (C, R, A, M, S, T) and `ideas.md`; gaps in `notes/issue-map.md`.
