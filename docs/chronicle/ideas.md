# Ideas (not decided)

## From the lessons

- **Every memory carries when and where**: day, session turn, place (zone), and who was there.
- **Look up anywhere you've been**, not just tags close by: any place, person or thing ever seen
  can be looked up, from any place.
- **People notes**: a page per person with plain facts said about them (job, favorite order,
  promises), written from what was said, so a fact doesn't depend on being judged important.
- **Pages, not chapters:** a new page when the place changes, who's around changes, the GM narrates a move,
  or the page gets long, so open-ended games still get pages (Dave: games don't always have chapters).
  Kept close to word for word, instead of merged summaries.
- **Mark breaks in recent turns** ("later, at the hoverpark") when the place or day changes.
- **No graph.** Plain lists and tables, unless a test shows something more is needed.

## Dave's ideas (Dec 29, 2026)

- **Alarms:** a character can set a reminder for later ("I need to be at work in 30 minutes"). When
  the time comes, a Current Situation line reminds them ("You meant to be at work by 9:00. It's 8:55").
  Also for plans with others ("meet at the gallery at dusk"). Start with an explicit action (free);
  pulling alarms out of conversation automatically would need an AI call. Test idea: plant an
  appointment and see if they keep it. Needs the world clock.
- **The desk: a relationships section and a memories section.** Memories are slots, filled with what
  the character needs most right now, always shown in time order. The hard part is getting the
  needed memories in and the unneeded ones out; even important memories don't always belong (a knight
  being knighted doesn't need his wedding last week on the desk, unless the king asks about his wife).
  Fit with *now* decides, not recency or importance (importance only breaks ties). Free signals for
  "now": who's present, where, the words of the last few lines, what was just asked, the time and
  alarms, the character's own reasoning, speech tags. Risks: plain words miss different wording
  (meaning search fixes it, at the cost of a search call); a desk that changes every turn breaks the
  prompt cache (keep it after the stable parts, change it only when "now" really changes).
- **The character marks what matters, in its own turn** (Claude's idea, to replace the writer): an
  optional small field in the turn ("worth remembering: ..."), and its own reasoning steers what comes
  onto the desk next turn. A few output tokens, no extra call.

## Questions to settle with tests

- How much word-for-word text fits in the prompt before cost stops levelling off?
- Is a writer AI call needed at all, or can pages be built from the notebook without one?
- Do we keep the line reader (a small AI call that spots "remember when..." questions)?

## Still to pick (from the Dec 29 brainstorm)

- Word-for-word lines: an AI may only pick which lines matter, never rewrite them.
- Search from anywhere (plain words first, meaning search as backup).
- People pages: lines said by or about someone, filed on their page.
- Engine marks importance (fact events, items, GM narration, first-heard names, numbers, speech tags).
- A "nothing found" note when a search comes up empty (helps against made-up answers; nudges behavior).
- Narrated GM move (engine/Studio): the GM adds a line saying what happened when moving characters;
  maybe a move-a-group action. (Could join the prerequisites.)
- Build "Chronicle 0" with no AI first, then add AI only where the score shows a gap.
- Copy scores and notes over when a 2.0 character switches to Chronicle (only if old saves matter).
- Whisper (later): speech only heard next to the speaker, can't be listened to from across the room.- Time phrases as time ranges (**Chronicle 2.0**, Dave Dec 30): turn "yesterday evening", "this morning", "last week" in a line into
  a time range from the current clock and boost memories in it (never a hard filter). Fills a gap vectors
  can't ("what did you do yesterday?"). Needs a phrase table per language (language game). Add when the
  score's time questions show the need.
- Weekdays (future): an optional "Day 1 is a Monday" clock setting. Dropped for now (Dave, Dec 30).

- Neighbours as headers only (Dave, Jan 1 2027): a lookup's before/after neighbour is there for the
  trail (where you were before and after), so show only its time, place and who, with a placeholder
  line under it ("(only the time and place of this memory are shown)") so two headers never run
  together. A neighbour that is also a real find, or already on the desk, shows in full; recent
  memories are never neighbours (already so). Test on the replays and the puzzle room.
- Forgetting (Dave, Jan 1 2027): a per-agent memory limit in chronicle.toml for games with many agents.
  Only old, hidden, already-carded memories can go; lowest keep score first: importance + 2 per lookup
  recall (up to 3) - 1 per 100 rounds since made or last recalled. Watch out: a memory that is the only
  record of a visit keeps the trail together. Only a real find counts as a recall: being brought in as
  a neighbour never refreshes "last used" or adds to the recall count.
- Leave engine replies out of memories (Dave, Jan 2 2027): a character's own "You listen to X." and
  feedback lines such as "You don't notice anything more about X.", "You don't see anything like that to
  look at." and "That object does not exist." are stored as memory lines today (14 of them on 7 late
  desks). They are replies to an action, not events: leave them out when the memory is made.
