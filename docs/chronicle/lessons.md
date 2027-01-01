# Lessons (from Affinity 2.0, Affinity 3 and the test runs, Dec 2026)

Everything here comes from measured runs, not guesses. Details: `affinity_3/notes/`.

## The scores we start from

| Test | Affinity 2.0 | Affinity 3 (last version) |
|---|---|---|
| Puzzle rooms: what happened in each room (18 asks) | 17/18 | 13/18 |
| Puzzle rooms: right room named | 18/18 | 16/18 |
| Café: which table came after X (12 asks) | 7/12 | 11/12 |
| Midway long game: day-1 facts at day 3 and 5 | mostly right | mostly wrong |

Chronicle has to beat the best of both on every row, aiming at 95-98%.

## What worked

- **Keeping things close to word for word** (Affinity 2.0). It's why 2.0 won the day-1 questions
  and the puzzle rooms: nothing got squashed or reworded away.
- **Knowing where everything happened** (Affinity 3's zones: area plus tagged object, and who was there).
  Now an engine hook every memory module gets.
- **Visits and a numbered time line**, oldest first, with `[visit 2 of 4]`. This is what won the café
  ("which table came after X").
- **Notes under a visit in the order they happened.**
- **Splitting the writer's work by place** (one episode per stretch in one area), so places don't blur.
- **Meaning search** (embeddings) to find old memories by what they're about.

## What didn't

- **The graph.** Dots and links barely did anything a plain list couldn't; merges almost never happened.
- **Summaries that merge memories.** They broke order (two visits squashed into one memory).
- **A lookup that only works for tags near you.** In the Midway game, 16 of 22 questions got no lookup
  at all: asked offstage there were no tags; asked in the café, "night market" couldn't match.
- **Memories with no day or place on them.** "Who did you meet at the night market the first evening"
  had nothing to match.
- **Plain facts depending on the writer judging them important.** Dad's job was one line in a
  conversation and was never filed.
- **Patching the text of the prompt** instead of the structure. Each fix moved the score a little and
  added code; together they felt like band-aids.
- **Size:** about 4,500 lines and 94 tuning numbers. Too many parts to reason about.

## Not memory, but found along the way

- **Scene jumps** (a script moving everyone to a new place) leave characters acting in the old place
  for a turn or two, because recent turns all describe it. Real play walks through doors. A memory
  design should still mark place and time breaks in recent turns.
- **Runaway replies** are now capped and retried once by the engine (kept).

## Rules that always apply

- The AI never knows who the player is.
- No forced behavior rules; behavior comes from the scenario and the character.
- Prompt caching matters: don't rewrite the top of the prompt every turn.
- Never summarize character backstories or lore secrets to Dave.
- The model is set only in Studio's `.env`; never print the key.
