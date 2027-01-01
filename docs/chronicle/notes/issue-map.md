# Issue map: what went wrong in Affinity 2.0 and 3, and what in Chronicle answers it (Dec 30, 2026)

Issues are the ones actually seen in runs (from `lessons.md`, `notes/baseline-affinity2.md` and the issue
list of Dec 29). Codes point at `requirements.md` (C, R, A, M, S, T) and `prerequisites.md` (P1 clock,
P2 speech, P3 timed actions, P4 inactive turns, P5 player side). Nothing is built yet, so "fixed" means
"the design answers it"; the score has to prove it.

**Status:** ✅ the design answers it · 🟡 partly · ❌ gap (nothing in the design yet) · ➖ not a memory issue

## Remembering when: order and time

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| No sense of order (café 7/12; "which table after our espresso talk" wrong 3/3) | 2.0 | C1 always in order; M1 one stamp per round; M5 two lists merged by time; T2 "Day 3 (yesterday)" | 🟡 order is answered, but **"what came after X"** needs the round *after* the one search finds, and nothing brings that neighbour along yet (see gaps) |
| Memories have no day or place | 2.0, A3 | P1 world clock; A4 time and place stamp on every memory; M1 header with who was there | ✅ |
| Summaries squash order (Ben's two visits merged) | 2.0, A3 | C2 no writer; rounds kept word for word | ✅ |

## Remembering where: places mixed up

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| Events land in the wrong place (plates in the crate room; noodles at the night market) | 2.0, A3 | A4 place stamps; A1 one paragraph per area; A3 areas always on the desk | 🟡 stamps make the place unmistakable, but the area paragraph is reworded by the R2 call and could itself mix two rooms; the score's puzzle questions will tell |

## Losing small facts

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| A fact said once gets dropped (Dad's job; Pip forgot the matcha by day 5) | 2.0, A3 | Every round stored word for word, nothing thrown away; S1 search brings it back | 🟡 stored for sure; whether it comes back depends on search fitting the question. Exact numbers and names (27, badge 12) are vectors' weak spot: S4 boost only if the score shows it |
| Keeping a fact depends on an AI judging it important | A3 | C2 no writer; dropping (M5) only takes a round off the recent list, it stays searchable | ✅ |
| Summary has a hard size cap (months of play won't fit) | 2.0 | No summary; storage is unlimited, only the desk has a budget (req. 19); 256-byte vectors | ✅ |

## Finding old memories

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| Lookup only worked for nearby tags (16 of 22 Midway questions got none) | A3 | S2 searches with "now" (latest round, place, people) from anywhere | ✅ |
| No lookup at all | 2.0 | S1 vector search, S3 keyword fallback | ✅ |
| Can't search across languages (Japanese café question) | 2.0 | S1 vectors (95% of Japanese questions found in the experiment) | ✅ (to re-test on rounds, S4) |

## Things that never happened

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| Going along with a made-up event (Marco/Ottilie argument, 3 of 6) | 2.0 | Not a memory issue (Dave's test, Dec 30): no desk, even a perfect one, could make it stop, because the character can't know what happened when it wasn't there | ➖ out of scope |
| Half-accepting it ("I wasn't there for that fire alarm") | 2.0 | Same test; and from the character's view the answer is reasonable | ➖ out of scope |
| Making up events during play (goblin cave, cookies) | 2.0 | Mostly roleplay flavor; a problem only if it contradicts a shared event that is on the desk | ➖ out of scope (watch) |

## Timing and busy scenes

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| Updates tied to the character's own turns (feelings lagged in busy scenes) | 2.0 | R2 counts rounds (every 8), not own turns | ✅ |
| Background writer fell behind or skipped things | A3 | No writer; storing a round is plain code, nothing to fall behind | ✅ |
| Everyone hears everything, so prompts fill with others' chatter | 2.0, A3 | P2 say needs targets; M3 leaves out moves, "is talking to", bookkeeping | ✅ |

## Size and messiness

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| Too many parts (4,500 lines, 94 tuning numbers, a graph that did nothing) | A3 | One budget knob (req. 19); no graph; no writer; simple split rules | 🟡 a design intent, not a guarantee; needs discipline while building |
| Facts and feelings mixed in one note | 2.0 | R4 people notes hold feelings; facts live in the stored rounds | ✅ (areas' paragraph may hold both, on purpose, A1) |

## Not memory, but they hurt memory tests

| Issue | Seen in | Chronicle design | Status |
|---|---|---|---|
| A GM move tells moved characters nothing; they keep acting in the old scene | 2.0, A3 | Not a memory issue (Dave, Dec 30): a GM who moves characters without narration is on the GM | ➖ out of scope |
| Identity slip after a scene jump (Tomas called himself Juno's dad) | 2.0 | Same cause as above | ➖ out of scope |
| Loops in long quiet scenes (napkins table by table) | 2.0 | Not a memory issue (Dave, Dec 30): the world should show it. A stocked table says so in its description, and the stock action only shows when there's something to stock (needs a skill/condition); that's scene design | ➖ out of scope |
| A renamed character's old name stays in others' memories | A3 | Not fixed in memory (Dave, Dec 30): named characters should have unique names; old lines and speech keep the name that was used, like real memory | ➖ out of scope |
| Answers the busy scene instead of the question | 2.0 tests | Fixed in the tests (asked alone on the bench) | ✅ (test fix) |

## The gaps

Test for whether something is a memory issue (Dave): is there a desk, even a perfect one, that would make the
character get it right every time? If not, it's not memory.

1. **"What came after X"**: search finds the round about X, but the answer is in the round after it.
   **Fix chosen: the neighbour rule (M7)**: bring the nearest round before and after with a different place
   tag. Language-free. Needs testing (the café questions) and may need work.

**On hold for testing (Dave, Dec 30):** **exact numbers and names** (27, badge 12) and **blurry rounds**: rounds help here, since search finds the
   event and the number comes along inside the round. The risk is that one vector for a whole round blurs a
   single line. First version: round vectors only (S2b). If the score shows misses: add line vectors (search
   by line, show by round); an exact-match boost for numbers and names only after that.

## New risks the design brings (not old issues)

- A desk that changes every turn breaks the prompt cache (M5 "once dropped, stay dropped" helps).
- Very long rounds in crowded scenes; an exchange split across two rounds (M4).
- Vectors were tested on short written memories, not whole rounds (S4).
- Providers without an embedding model fall back to keyword search, with no other language (S3).
- The R2 call now judges areas as well as people; it may get sloppier in busy scenes (A2).
