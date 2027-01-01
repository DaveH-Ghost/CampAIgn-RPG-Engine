# Prerequisites: engine and Studio features before Chronicle

Agreed with Dave on Dec 29, 2026 (discussion only; nothing built yet). These are engine/Studio
features, not part of Chronicle; like zones, every memory module gets to use them. Chronicle's
storage design builds on them, so they come first.

**Suggested order:** 1 world clock (small, everything else needs it), 2 speech rework (changes what
memory receives), 3 actions that take time (biggest; needs the clock, not Chronicle, so it could run
alongside Chronicle). Inactive turns (4) go with the clock.

---

## 1. World clock

- A game time in the session: **day number + time of day, always a 24-hour day** (an altered day
  would confuse characters and cost tokens to explain).
- **Advances a fixed step after each full round** (every active character has taken a turn), not per
  turn, so a crowded scene doesn't make the day race. The GM sets **minutes per round**.
  (Reference point: 6 game minutes per round = a 12-hour day in 120 rounds.)
- **GM controls:** set the time, set minutes per round, skip ahead ("the next morning").
- **Characters see the rough time** ("Day 2, mid-morning") in their Current Situation lines (rebuilt
  every turn, never stored in memory).
- **Every memory entry is stamped** with game time and place, for any memory module.
- Saved with the session; undo winds it back.
- Also the foundation for **autopilot** later (scripted inactive characters following a schedule:
  open the shop at 7:00, restock every hour).

Open: does the clock pause while the GM sets up? Exact Current Situation wording.

## 2. Speech rework: say, shout, listen, speech tags

- **shout:** heard by everyone in the room (how speech works today).
- **say:** needs targets (one or more people); only they hear it.
- **listen:** an action that shows up on characters who are using say. Listening to someone gives
  you the last thing they said, and from then on everything they say or hear with say. (So you also
  hear what was said just before you started listening.)
- **Speech tags:** a line can carry **up to two tags from a fixed list** (friendly, teasing, sarcastic,
  angry, worried, flirty, apologetic, …; about 15-20 words) **plus positive, negative or neutral**.
  - Optional: a line without tags counts as neutral (no forced behavior).
  - **The tags travel with the line and everyone takes them as true:** every hearer sees them
    ("Praxis says (sarcastic, insulting, negative): ...") and they go into memory with the line.
  - No misreading and no lying built in; that's advanced and comes later, if ever. A player can see
    the sarcasm and roleplay it going over their head; that's their choice.
  - Players: optional tag pickers in Studio, never required. Everyone gets the same tags, player or
    AI (the AI never knows who the player is).
  - Why: gives memory a meaning signal (what to keep on the desk, warm vs hostile lines for
    relationships, "when was someone mean to me") without a writer call.
- Why this matters for memory: today everyone in a room hears everything; with say, memory only gets
  what the character was told or overheard, so it's smaller, cleaner and more like real life.
- Memory tests must plant facts with this in mind (a line said to Pip is only heard by Pip and listeners).

**Answered by Dave (Dec 29, 2026):**
- **Bystanders see that a conversation is happening, not the words:** "<Agent 1> is talking to
  <Agent 2>", like a move line. It creates no memory; it's what makes the **listen** action available.
- **Listening stops on the listener's own next turn;** they can choose to listen again or move on.
  **Range: anywhere in the same area** (Dave). A whisper that needs being next to each other can come
  later; not now.
- **A say with no target:** the first time (and only if no other failure already happened that turn),
  the turn is asked again with a short line at the bottom of the prompt, e.g. "say needs a target; to
  speak to everyone here, use shout". At the bottom, so the rest of the prompt stays cached. Same idea
  as the engine's existing retry-once for bad replies.
- **Positive, neutral or negative is always part of a line;** if an agent (or player) gives none, it's
  neutral.
- **The tag list** (proposed by Claude, approved by Dave Dec 29): 16 words: friendly, teasing, sarcastic, angry, worried,
  sad, happy, excited, flirty, apologetic, grateful, curious, nervous, serious, insulting, praising.

**Decided Dec 30, 2026:**
- **Shout is its own choice, not "everyone" in the target list** (Dave: so the agent doesn't get lazy and
  just pick "everyone"). In the turn: `say` + `to` (names) for talking to people, or a separate `shout`
  field. In Studio: a Shout toggle next to the say box; turning it on hides the To picker, so the two can't
  contradict each other. Same for players, the GM's manual turns and `/command`.
- **One speech per turn: say or shout, never both** (Dave). A turn with both gets the same one retry as a
  say with no target (a short line at the bottom of the prompt).
- **Tags in the turn** (Dave): `"tone": ["sarcastic", "teasing"]` (up to 2 words from the 16) and
  ~~`"feel": "positive" | "neutral" | "negative"`~~ **feel dropped Dec 30** (hallway test: with no definition
  it repeated or contradicted the tone; defined as "how it sounds" it came back neutral 9 of 9; tone alone
  carried sarcastic vs nervous fine; Dave: try without). Tone optional. Words not on the
  list are dropped quietly (no retry: a wrong tone isn't worth a second call). Ignored when there's no say
  or shout. Others see: "Juno says to Pip (sarcastic, teasing, negative): Oh sure, great idea."
- **Speech is about attention, not secrets** (Dave, Dec 30, after the prom test: Brooke said "..., Wendy."
  with only Daniel in `to`, and Wendy missed it). The point of say/listen is that a crowded room doesn't make
  everyone remember every line. When A says something to B they have **attention** on each other (both
  ways) for 3 rounds, refreshed whenever either says something to the other; each hears everything the
  other says. **A line said to a group links the group** (Dec 30): the people in one `to` get attention on
  each other too; one-to-one lines link nobody else (no barkeep hub; "hear what's said to your partner"
  was dropped for that reason). Hidden from prompts. Shouts give none; listen stays a look-in until the listener's next turn.
  Secrets would be a later whisper. (Guessing who's addressed from names in the words was tried and
  dropped: you can talk *about* someone without talking to them.)
- **Listening is visible, like any other action** (Dave): it's a normal action aimed at the speaker, with
  an ordinary result everyone in the area sees: "Amy listens to Pip." Not secret (eavesdropping/stealth
  would be a later whisper-type feature). It uses the turn's action slot; speaking in the same turn is
  still fine. **Not a memory** (Dave, Dec 30, changed from the first answer): like a move, the listening line
  is left out of memory (M3); the words heard while listening go in. Engine: step / witness kind `listen`,
  heard line on the step's `speech`.

## 3. Actions that take time

- **Durations are in rounds.** 1 round = happens on the turn you take it (every existing action, so
  nothing changes for current scenes and handlers). 0 rounds doesn't exist (nobody acts twice in a
  turn). 2+ rounds = the character is busy for the following turns and the result lands when the last
  round is done.
- **The time shown is math:** "Make a latte: 3 rounds (about 18 minutes)", from the clock's minutes
  per round, so it updates by itself when the GM changes the clock speed.
- **While busy:** speaking is allowed; moving or doing another action cancels it, the result does not
  happen, and the character is told so. The busy state shows in Current Situation ("You're making a
  latte, 2 of 3 rounds left").
- **Some actions make a character inactive for a while:** nap, sleep. Others see a **wake** action on
  a sleeping character (Juno waking Marco on the couch to tell him she got the job). On waking they
  catch up on what they missed, like inactive characters do today. Sleep can last a number of rounds
  or until a clock time ("until 07:00"; the engine works out the rounds when they lie down).
- **Travel example** (to show how it works, not to build now; Midway is scene-based): a door with
  "drive to the Bell & Bow" puts Juno inactive in an empty area for 30 minutes until she arrives.
- Undo and saves must keep an action in progress (most of the work and bugs will be here).

## 4. Inactive characters take their turn (and skip it)

- Inactive characters may take turns in the future, but programmatic ones (autopilot). For now an
  inactive character **is given its turn in the round and skipped immediately**, so rounds count
  honestly and autopilot can fill the turn in later.

## 5. The player's side (agreed Dec 30, 2026)

Each player control is built **alongside its engine feature**, not afterwards. The player is just another
character: whatever the AI can do, the player can do through the same actions (this also keeps "the AI
never knows the player" honest).
- **Clock:** the player sees the same time line as the AI. The GM gets set time, skip ahead and minutes per
  round.
- **Speech:** choose shout or say; say needs targets (default to whoever they last spoke with, to save
  clicks); optional tag pickers (up to 2 tags + positive/neutral/negative, neutral by default); listen
  shows as an action on someone who is talking; tags show on other people's lines.
- **Timed actions:** actions show their length ("3 rounds, about 18 minutes"); a busy bar while it runs,
  with a warning that moving or acting cancels it; asleep or inactive skips the player's turn, and others
  can wake them.

## Release

Chronicle ships with Engine and Studio released together (Dave, Dec 30), so Studio's dev branch uses these
features directly; no hiding them for Engine 2.0.2.

