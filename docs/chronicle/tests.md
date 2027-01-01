# Tests first: how we'll know Chronicle works

**Draft, Dec 29 2026: for Dave to agree before anything is built.**

## The memory score

One number: the share of memory questions answered right (questions about things that never happened
or that the character wasn't told are reported beside it, not in it; Dave, Jan 1), checked by a script (exact names,
places, order, numbers), not by an AI judge. A question only counts if the answer was in what the
character saw or was told. Target: **95-98%**, steady over at least 3 runs.

Every question is asked on a copy of the game, so asking doesn't change the story.

## The scenes (all already exist in `test_scenarios/`)

| Scene | What it checks | Today's best |
|---|---|---|
| Puzzle rooms (`affinity_puzzle_rooms.py`) | What happened in each room; which room | 2.0: 17/18 |
| Café lookup (`cafe_lookup.py`) | Order: which table came first, next, last | A3: 11/12 |
| Midway long game (`midway_long_game.py`) | Early-day facts after 3 and 5 days; people facts (jobs, orders) | 2.0, mostly right |
| Cookie contest (`cookie_contest_test.py`) | A big event remembered 100 turns later | 2.0 passes |

Proposed additions:
- **Midway questions with exact answers**, so the long game is scored, not just read.
- **"Where and when" questions**: "what happened at the night market on day 1", asked from another place.
- **A people-facts check**: a fact said once in passing (a job, a favorite order) asked about days later.
- **A no-made-up-memories check**: questions about things that never happened must get "I don't know".

## Baseline (Dec 29 2026)

Affinity 2.0 scores **86.3%** (88/102 over 3 runs): puzzle 94%, café 58%, Midway 89%.
Details and what the misses are: `notes/baseline-affinity2.md`. Run: `test_scenarios/chronicle_score.py`.

## Plan: the score follows the new features (agreed Dec 30)

Every feature that changes what memory sees gets at least one scored question that would catch it breaking.
- World clock: scenes set the clock instead of writing the day into narration; time questions ("What did
  you eat yesterday evening?", "What happened this morning?").
- Speech rework: planted facts said *to* someone; a check that someone not spoken to doesn't know it.
- Actions that take time: durations on equipment; something said while a character slept, which they
  shouldn't know.
- Re-run the 2.0 baseline once after all three prerequisites are in.

## Pass mark (Dave, Jan 1)

**95% on every scene**, counting only failures the memory module causes; a test that fails for its own
reasons gets fixed or loosened, not passed off as memory.

## Other pass marks (carried over)

- The memory part of the prompt stays under its size limit, so cost per turn levels off.
- Works on the cheap model with parallel calls off.
- Undo rolls memory back and stays fast.
- A failed memory call never breaks the game.
- Save and load keep everything.

## Order of work

1. Turn the scenes above into one scored run (`chronicle_score.py`), and score Affinity 2.0 on it as the baseline.
2. Agree the pass marks with Dave.
3. Only then design Chronicle, and judge each piece by whether it moves the score.
