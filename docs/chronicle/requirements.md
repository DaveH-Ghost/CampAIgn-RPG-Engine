# Requirements

What Chronicle must do. Only items Dave has agreed to go here.

## Carried over from Affinity 3

Dave agreed to these for Affinity 3 on Dec 28 2026 (full wording: `affinity_3/requirements.md`).
**Reviewed for Chronicle Jan 1 2027:** Dave kept 11 and 24 and left the rest to Claude's review; all stay
except where a note below changes or defers one.

1. Cost per turn levels off (the prompt part of memory has a maximum size).
2. Works on cheap models (DeepSeek Flash on OpenRouter).
3. Works with parallel calls turned off.
4. Inactive characters cost nothing and catch up when woken. **Jan 1:** a character runs any pending
    relationship update when it goes inactive (see R6).
5. Facts the engine knows for certain go into memory, only for those who perceived them.
6. Old memories come back when they're relevant.
7. Relationships are a score plus the reasons behind it.
8. Big events a character witnessed stay remembered.
9. A character knows only what it saw or was told.
10. A new memory module in the engine's registry; old saves still load. **Jan 1:** saves keep loading, but
    an Affinity 2.0 character is **not** converted to Chronicle (separate modules; a user copies what they
    want, by hand or with an AI).
11. Studio has a debug view of what a character remembers and why. **Confirmed for Chronicle (Dec 29):** a
    new memory window, **read-only first** (the desk: areas, relationships, memory slots; and the time-stamped
    memory list behind it).
12. Memory is saved in session files.
13. Friendly to the prompt cache.
14. The AI never knows who the player is.
15. Undo works and stays fast.
16. Memory depth follows importance.
17. Characters remember what they believe others know. **Deferred (Jan 1, Claude's review):** not in the
    first version; it needs 9 and 20 working first and no scene scores it yet. Add a scored question
    before building it.
18. Memory lasts for months of play; old memories fade from the prompt but are never deleted.
19. Only the prompt part has a size limit. **Confirmed for Chronicle (Dec 29):** one **desk budget** setting
    (start 4,000 tokens, GM can set it per character, `--budget` on the score script to test 2k/4k/6k). How it
    splits between areas, relationships, memory slots and recent turns comes from simple rules, not one
    setting per part. Goal: the smallest desk that still scores 95%+.
20. No made-up memories: every memory records the turn(s) it came from.
21. A failed memory call never breaks the game.
22. Memory work doesn't noticeably slow turns.
23. Starting memories from a scenario. **Confirmed for Chronicle (Dec 29):** a scenario can give a character
    a few lines with a **free-text time label** ("Before the move, on Earth", "Last summer"; no negative days),
    always listed before everything from play, plus starting scores and paragraphs for people and areas.
24. The GM can fix memory (edit, remove, add). **Confirmed for Chronicle (Jan 1)**, built after the
    read-only memory window (11).
25. "It works" is tested, not guessed.

## New for Chronicle

### Memory (Dave, Dec 29, 2026)

C1. **Memories are always listed in order and time-stamped** (game time from the world clock, and place).
    Nothing is ever merged or reworded in a way that breaks order.
C2. **No writer call for memories.** A memory writer isn't expensive, but it adds up and feels like a
    workaround. (The relationship update, R2, stays.) What decides what matters must come from free
    signals: the engine, speech tags, the character's own turn.

### Relationships (agreed Dec 29, 2026)

R1. **Relationships work like Affinity 2.0's:** a score from -10 to +10 and a short note per person.
    Strangers get no line; only people who interacted with the character get updated; a person's
    line shows only when they're present or mentioned, at the end of memory (cache-friendly).
    Reuses the shared ladder code (`affinity_ladder.py`).
R2. **(Changed Dec 29: counts rounds now, start every 8 rounds; see M1.)** Originally: **updated by a turn counter, not by chapters or the summary timer.** Count the turns the character
    has seen since the last update: each turn counts once, whoever took it and however many parts it
    had (move + emote + speak = 1); the character's own turns count; a GM narration counts as 1.
    At the threshold (start at **40**, tuned by the score) one AI call updates everyone who appears in
    those turns, like 2.0's Call B; the AI decides who actually interacted.
R3. **The update sees the actual lines** from those turns, plus each person's current score and note.
R4. **(Changed Jan 1: one paragraph holds feelings *and* facts about the person, a second net for what the memory slots miss; see decisions.)** Originally: **The note holds feelings and impressions;** plain facts about a person (job, usual order) are not
    its job (where they live is still to be decided with the other memory parts).
R5. **Works in any game,** structured or open-ended: nothing waits for a scene or chapter to end.
R6. **(Dave, Jan 1)** A character **runs any pending relationship update when it goes inactive**
    (leaves the scene, sleeps), instead of waiting for the round counter. Fixes the prom gap (Daniel
    picked a date in 4 turns and left with no update).

### Areas (agreed Dec 29, 2026)

A1. **Every area the character has been in gets a relationship entry,** like a person: a score from
    -10 to +10 and **one paragraph** the AI writes freely about the place from what it saw (how it
    feels about it, what happened there; no set structure). Areas never visited get no entry.
A2. **Updated in the same call as relationships (R2):** the area is included like another character.
A3. **Areas are always on the desk,** each with **"Last visited: <time>"** (world clock). In a game with
    many areas, only the 5 most recently visited.
A4. **Every memory carries its time and place** as a short stamp: area, plus the zone when there is one
    (zones are only for adding tags). Format to test, with and without labels:
    `Time: Day 3, 11:30 AM, Location: Cafe at Table 3` vs `Day 3, 11:30 AM, Cafe at Table 3`.

### What a memory is (agreed Dec 29, 2026)

M1. **1 round = 1 memory** (Dave's idea): everything the character noticed in one round, stamped once with
    time and place and **who was there**, e.g. `Day 1, 7:40 PM, Night market (with Kestrel, Tomas)`.
M2. **Recent rounds** are always on the desk; **memory slots** hold older rounds picked by fit with now.
    Everything is shown in time order; a round never appears twice.
M3. **What goes in:** speech the character heard (said to them, shouted, overheard by listening) and their
    own speech, with speaker and speech tags; emotes of people they're with; actions with a result (made,
    gave, ate with its taste line, picked up, put on); GM narration and fact events; their own failed
    actions. **Left out:** moving inside an area, "<A> is talking to <B>", listening ("Amy listens to
    Pip.", own or seen; Dave, Dec 30: like moves; the words heard while listening still go in), engine
    bookkeeping ("You are already next to..."), other people's failed actions. A round with nothing kept makes no memory.
M4. To watch (fix only if the score shows it): very long rounds in crowded scenes (trim to the matching
    lines when pulled in); an exchange split across two rounds (bring the round before along).
M5. **Two lists, merged by time** (Dave, Dec 29): **recent memories** start full and the algorithm *drops*
    rounds that aren't needed; **lookup memories** are older rounds *brought up* by search. Both are merged
    in time order on the desk. Details: the last ~3 rounds are never dropped; once dropped, a round stays
    out of the recent list (so the prompt doesn't flip and break the cache) but is searchable right away, so
    lookup can bring it back; no round appears twice; one rule splits the budget (e.g. lookups up to a
    quarter of the desk budget); dropping and lookup use the same fit-with-now signals (vector similarity,
    whether the character was involved, speech tags, who's present).
M6. **Who a memory is "with"** (Dave, Dec 30), shown in the round header. Someone is "with" the character if,
    in the last 3 rounds **in the current area**: they spoke to the character, the character spoke to them,
    they aimed an action at the character (gave, woke, waved at, attacked...), or the character aimed one at
    them. **Shouting** counts only if both shouted within those 3 rounds. They must still be in the same area
    and active (asleep or inactive = not with). Changing area starts fresh: the header is a tag, and the area
    changes the tags anyway. Silent bystanders aren't listed (accepted: silence makes no memory, and the
    rounds where they arrived or left are already stored). Keeps crowds (and later autopilot crowds) out of
    the header. Needs the speech rework (say with targets).
M7. **Neighbour rule for lookups** (Dave, Dec 30; first version, may need work): when search finds an old
    round, also bring the nearest round **before** and the nearest round **after** it whose place tag is
    different (another zone, or another area), skipping rounds in the same spot. Neighbours are shown as
    whole rounds. Why: answers "what came after / before X" in any language, with no word lists, for only
    2 extra rounds per hit. The tags only choose the neighbours; zones count as a new spot here but do not
    reset "with" (M6). Open: overlapping zones (use the smallest?); a character who stays put may get a
    neighbour hours away (allowed, the time stamp shows it); lookups are tight (busy round about 175 tokens,
    so 1-2 lookups with neighbours fit in about 1,000 tokens).

### Search (agreed Dec 29, 2026)

S1. **Vectors are the main search** (qwen3-embedding-8b on OpenRouter; tiny 256-number vectors, 256 bytes per
    memory). Why: the Affinity 3 vector experiment found the right memory in the top 3 for 94% of questions
    vs 37% for keyword, and keyword found 0 of 43 Japanese questions; the language game needs search across
    languages. Mixing keyword into vectors was slightly worse there.
S2. **Each round gets one vector when stored;** each turn searches with "now" (the latest round, the place,
    who's there). An embedding is a lookup, not a writer, so it fits C2. Cost about a cent per million tokens.
S2b. **First version: one vector per round only** (Dave, Dec 30: saves space). Later, only if the score shows
    rounds matching too blurrily: also a vector per line ("search by line, show by round"), both made in the
    one batched `get_embeddings` call, combined by taking the higher score or a blend. Vectors live in RAM
    during play and are saved with the game (rebuilding on load would cost calls and need internet); a line
    heard by several characters needs its vector made only once.
S3. **Keyword search is the fallback** when the provider has no embedding model (Featherless).
S4. **To re-test on rounds** (the experiment used short written memories; rounds are longer with several
    speakers). An exact-match boost for numbers and names only if the score shows them going missing.

### Time on the desk (agreed Dec 30, 2026)

T1. **Memories store only absolute game time** (Day 3, 9:40 AM). Relative words are never stored, in the
    memory or its vector, because they go stale ("this morning" becomes "yesterday morning").
T2. **The desk shows a relative word next to the time,** worked out fresh when the desk is built:
    `Day 3 (yesterday), 7:40 PM, Night market`. Spares the AI the date math. It only changes at game midnight,
    so the cache barely notices. No weekdays for now (Dave), just day numbers.
