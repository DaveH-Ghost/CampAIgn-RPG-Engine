# Decisions

- **Dec 29, 2026:** Affinity 3 removed from Engine and Studio (tag `affinity-3-prototype`); its engine
  hooks stay. The next memory system is called **Chronicle**, built tests-first, aiming at a 95-98%
  memory score. No Engine PyPI release until Chronicle is ready.
- **Dec 29, 2026:** Relationships carry over from Affinity 2.0 (score + note), with one change: they
  update every 40 turns seen (a turn counts once, whatever its parts) instead of every 10 own turns.
  Why: 2.0's own-turn timer lags in busy scenes (a character may act once per six turns), and Dave
  pointed out that games don't always have chapters, so nothing may wait for a chapter to end.
  Counting raw lines was rejected because one turn (move, emote, speak) records several lines.
  40 = about 8 actions each with 5 people. Requirements R1-R5.
- **Dec 29, 2026:** Before Chronicle, the engine gets: a world clock (24-hour day, GM sets minutes per
  full round), a speech rework (say needs targets, shout = whole room, listen, speech tags), actions
  that take time (in rounds; 1 round = instant), and inactive characters given their turn and skipped.
  Details: `prerequisites.md`. Why: "when and where" is a big issue and CampAIgn has no game time; the
  clock is also the base for autopilot.
- **Dec 29, 2026:** Speech tags travel with the line and everyone takes them as true. Misreading and
  lying are too advanced to design around now (Dave tested lying: it works, but not yet); a player can
  roleplay missing the sarcasm.
- **Dec 29, 2026:** Chronicle memories are always in order and time-stamped (C1), and there is no
  writer call for memories (C2).
- **Dec 29, 2026:** Areas get relationships too (A1-A4): score + one free paragraph, updated in the R2
  call, always on the desk (5 most recent if there are many) with "Last visited". Why: there are few
  areas, so they can always be loaded; the paragraph gives a one-line answer to "what was that room
  like?" (the puzzle-room mix-ups), and memories carry their area so the two tie together. Dave: one
  free paragraph, no structure ("it's an LLM, it doesn't need floaties"). Zones only add tags; a
  memory's place stamp is "area at zone".
- **Dec 29, 2026:** Requirements 11, 19, 23, 24 settled for Chronicle: a read-only memory window first
  (GM edits later); one tunable desk budget starting at 4,000 tokens (2.0 shows about 1,500 and scored
  86%; word-for-word lines are hungrier, so test 2k/4k/6k); starting memories use a free-text time label
  instead of negative days. Speech tag list approved; listening range = same area (whisper later).
- **Dec 29, 2026:** 1 round = 1 memory (Dave), stamped with time, place and who was there; recent rounds +
  memory slots of older rounds, all in time order. Relationships now update every 8 rounds (was 40
  turns; about the same with 5 people) so everything runs on one clock. Moves, "is talking to" lines
  and engine bookkeeping are left out of memory (M3).
- **Dec 29, 2026:** Two memory lists (M5, Dave): recent memories drop what isn't needed, lookup memories
  bring old rounds back by search, merged by time. Pure removal alone couldn't bring back something old.
  Search: vectors first, keyword fallback (S1-S4), from the Affinity 3 vector experiment.
- **Dec 30, 2026:** Relative time words on the desk ("Day 3 (yesterday)"), computed fresh, never stored (T1-T2).
  Time phrases as lookup ranges and weekdays are future ideas.
- **Dec 30, 2026:** Chronicle ships with Engine and Studio released together, so the prerequisite features
  (clock, speech, timed actions) don't need hiding in Studio for Engine 2.0.2. Studio's dev branch can rely
  on the dev engine for them.
- **Dec 30, 2026:** Scene jumps without narration are on the GM, not memory. Renames are not fixed in memory:
  named characters should have unique names, and old lines keep the name used at the time.
- **Dec 30, 2026:** Test for a memory issue (Dave): is there a desk, even a perfect one, that would make the
  character get it right every time? If not, it's not memory. By that test, going along with or half-accepting
  made-up events is not a memory issue.
- **Dec 30, 2026:** Loops in quiet scenes (restocking table by table) are scene design, not memory: a stocked
  table should say so in its description, and the stock action should only show when it's needed.
- **Dec 30, 2026:** First Chronicle uses one vector per round only, to save space (S2b). Line vectors and an
  exact-match boost wait for the score to show they're needed.
- **Dec 30, 2026:** "With" in a round header means people the character actually dealt with (spoke to, was
  spoken to, gave/received an action; shout only if both shouted) in the last 3 rounds in the same area, still
  there and active (M6). Not everyone in the area: crowds would fill every header.
- **Dec 30, 2026:** Neighbour rule (M7, Dave's idea): a looked-up round brings the nearest round before and
  after in a different spot. Word lists for "after/before/then" would need every language; always bringing
  ±3 rounds would fill the lookup budget with one hit.
- **Jan 1, 2027:** Search mixes vectors and keywords by rank (reciprocal rank fusion), now the default (Dave's
  idea, tried before adding line vectors, which would bloat memory with many characters). On one recorded
  Midway game replayed 3 times each: mix 63/75 (84%) and 27/27 on never-happened/wasn't-told, vectors alone
  59/75 (79%), Affinity 2.0 64/75 (85%). Vectors alone lost facts among look-alike rounds (Juno's dad's job,
  6/6 missed); an exact rare word ("job") finds them.
- **Jan 1, 2027:** Tests replay a recorded game (Dave): the AI's story turns are saved once (`--record`) and
  played back (`--replay`), so every memory module gets the same story, filler included, and only the
  questions cost money. Dice are seeded; a replay reports turns that came out differently (0 so far).
- **Jan 1, 2027 (R4 changed):** a relationship's paragraph holds **feelings and facts** about the person, one
  paragraph (Dave). It's a second net for things the memory slots miss; facts may drop out of it, the rounds
  still have them. Pending updates run when a character goes inactive (R6).
- **Jan 1, 2027: v2 (cards) beats v1 on the same recorded Midway game**, 3 replays each: memory questions
  72/75 (96%) vs 63/75 (84%); Affinity 2.0 was 64/75. Only the race number still misses (the question
  never names Kestrel, so her card doesn't show). Never-happened/wasn't-told 24/27 vs 27/27: one real
  miss (asleep Juno mixed the transfer up with her dad's move), one checker flaw (Pip said "news to me"),
  one open guess. Cards take about 1,000 tokens of the desk. Cost of the 3 v2 replays: about $0.10.

- **Jan 1, 2027: vectors halved to 128 numbers and packed** (Dave): stored as 4-byte numbers (array "f")
  instead of a Python list, saved as base64. Same recorded Midway game, one replay each: Juno's memory at
  the end 537 KB → 192 KB RAM (vectors 371 KB → 27 KB), save 179 KB → 102 KB; memory questions 11/13 both,
  prompt size the same. Older saves with 256-number lists still load (cut and scaled again).
- **Jan 1, 2027: search fixes, one replay each on the same Midway game** (steps 3 and 4 twice), graded on a
  curve (how far the answer memory sits above the average memory): (1) a lookup hit goes in before its
  neighbours; (2) keyword search scored with BM25; (3) Qwen3 search text gets its task line:
  memory 25/25 and 24/25, answer stands out at median 1.55 (was 1.24), 14/25 answers at 1.5 or more
  (was 7/25) while keeping 5% of old memories. (4) Leaving place and names out of the vector search text made
  it worse (1.39, 12/25) and was undone: in Midway the fact usually comes from the same people.
- **Jan 1, 2027: importance 1-10 per memory, from the card update** (Dave likes it; measured, not used
  by the desk yet). Midway replay: 25/25 memory questions; the planted-fact memories got 5-7, median of
  all old memories 5. Tavern (no planted facts): most memories 3-4, serving rounds 2, real news 7-8.
  Checked by the planted line itself (the earlier checker counted any memory with the answer word):
  of 22 hidden answer memories, curve z >= 0.6 keeps 21 (29% of old memories kept); z >= 0.6 **and**
  importance >= 5 also keeps 21 with only 19% kept. The one miss is a time question ("evening of Day 3",
  z 0.0, importance 4): it needs the time stamp, not a value. Rules picked on Midway alone: check on a
  second game before using them.
  The search-fix numbers above used the old checker; regraded, hidden answers at z >= 1.5 went from
  6/22 (before) to 10/22 with the Qwen3 task line (it still helps, by less than first reported).
- **Jan 1, 2027: crop for older recent memories, on trial (off by default).** Each recent memory older than
  the newest 5 is judged once, when it has an importance: kept if it fits now strongly (curve 1.5+) or
  somewhat (0.6+) with importance at or above the character's median; else hidden (still stored, carded,
  searchable). Replays, crop off vs on: Midway prompt median 6,840 → 6,006 tokens (second half 7,346 →
  6,744), memory questions 25/25 both; harbor (second recorded game) 4,068 → 3,685 (second half 5,160 →
  4,273), memory questions 20/22 both. Prompt caching not measured yet.
- **Jan 1, 2027: harder crop by default, numbers in `memory_modules/chronicle.toml`** (Dave). Crop after 3
  (was 5), fit 1.0 (was 0.6), strong 1.5. Two replays each on Japanese lesson, harbor and Midway tapes:
  normal crop vs harder crop with v3 facts vs harder crop alone. Memory questions the same within replay
  noise for all three; memory tokens per turn 6-11% lower with either harder crop (Japanese 2,003 → 1,787,
  harbor 2,118 → 1,917, Midway 2,646 → 2,471). v3 facts gave no extra saving and made card updates write
  about 2.5x more output (Midway ~30k → ~76k tokens per game); output costs about 4x input, so v3 costs
  more than it saves. Facts written by the card update duplicate the facts already on the cards.
- **Jan 2, 2027: version 3 (facts) removed** (Dave). Same answers as version 2 on the same tapes, no saving
  the harder crop alone doesn't give, about 2.5x more card-update output, and it kept a second copy of facts
  the cards already hold. The code is kept at tag `chronicle-v3-facts-trial`. Old saves with "facts" load
  fine (the field is ignored).
- **Jan 2, 2027: forgetting, with a keep score** (Dave). Past `max_memories` (chronicle.toml `[forget]`,
  or per character; 0 = no limit, the default for now) a character forgets old memories, lowest keep score
  first: importance + 2 per time a lookup found it (up to 3) - 1 per 100 memories since it was made or last
  found. Only memories that left recent and already went to a card update can go, so the newest always stay
  and the gist lives on in the cards. A neighbour never counts as found. Age counts memories made, not game
  rounds (rounds can be missing without a clock, and it tracks how much else happened).
- **Jan 2, 2027: neighbours show only their header** (Dave): time, place and who, plus a line saying only
  that much shows. A neighbour that is also a find shows in full; recent memories are never neighbours.
- **Jan 2, 2027: failed or found-nothing steps make no memory line** (`nothing_happened`): "That object does
  not exist.", "You don't see anything like that to look at.", out of reach, listening to a line already
  heard. The character is still told and witnesses still see the passive line.
