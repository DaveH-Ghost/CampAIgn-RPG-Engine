# Chronicle: planning folder

The workspace for CampAIgn's next memory system, **Chronicle**, which replaces the retired
Affinity 3 (removed Dec 29 2026; kept as the git tag `affinity-3-prototype`). Like before,
this folder lived outside the repos until Chronicle work started (Jan 1 2027); it now lives in the
engine at `docs/chronicle/`.

**Start here in a new session:** read this file, then `lessons.md` (what Affinity 3 and the
tests taught us), then `tests.md` (how we'll know Chronicle works).

## Files

| File | What goes in it |
|------|-----------------|
| [lessons.md](lessons.md) | What worked and what didn't in Affinity 3 and Affinity 2.0, from real test runs |
| [tests.md](tests.md) | **Tests first.** The memory score, the scenes we test on and the pass marks |
| [roadmap.md](roadmap.md) | **Checklist of everything before Chronicle can start** |
| [notes/issue-map.md](notes/issue-map.md) | Every issue seen in 2.0 and Affinity 3, matched to the Chronicle design that answers it, and the gaps |
| [prerequisites.md](prerequisites.md) | **Engine/Studio features to build before Chronicle** (world clock, speech rework, actions that take time) |
| [requirements.md](requirements.md) | What Chronicle must do. Only things Dave has agreed to |
| [ideas.md](ideas.md) | Possible designs, not decided |
| [open-questions.md](open-questions.md) | Questions for Dave, with his answers once given |
| [decisions.md](decisions.md) | Dated log of what was decided and why |
| `notes/` | Anything longer: test results, sketches, prompt drafts |

## How we work here

- **Tests come first.** No design gets built until there's a test that can tell whether it worked,
  with a score we can check without an AI judge. The target is a 95-98% memory score.
- Ideas start in `ideas.md`; when Dave agrees, they move to `requirements.md`, and the decision goes
  in `decisions.md` with the date. Questions go in `open-questions.md`; answers are written next to them.
- Keep it small ("tiny cartridge"): every part, token and dollar must earn its place. If a part
  doesn't raise the score, it goes.
- Old background and test history: `E:\CampAIgn_dev\affinity_3\` (especially `notes/midway-long-game.md`
  and `notes/live-tests-affinity3.md`). Test scripts: `E:\CampAIgn_dev\test_scenarios\`.

## Status

- **Dec 29, 2026:** folder created right after Affinity 3 was removed. Seeded with lessons, a
  first test plan, and the Affinity 3 requirements carried over for Dave to re-confirm.
  Nothing about Chronicle's design is decided yet.
- **Dec 29, 2026:** the memory score is built (`test_scenarios/chronicle_score.py`: puzzle rooms, café,
  Midway with planted facts; checked by script). Affinity 2.0 baseline: **86.3%**. 
- **Dec 29, 2026:** Midway reworked to Dave's original story (turned down as a human, comes back
  openly in fake ears and tail as RPG gear), with GM narration at scene changes and questions asked
  alone. No runs until Chronicle has something to score. Next: pick ideas.
- **Dec 29, 2026:** relationships decided (R1-R5: 2.0's score + note, updated every 40 turns seen).
  Memories always in order and time-stamped, and no writer call (C1-C2). Prerequisites agreed
  (`prerequisites.md`): world clock, speech rework with speech tags, actions that take time, inactive
  turns. Next: build the prerequisites (clock first), then design Chronicle's desk and storage.
- **Dec 30, 2026:** design talk finished. Decided: areas as relationships (A1-A4), 1 round = 1 memory and what
  goes in (M1-M4), two desk lists merged by time (M5), vector search with keyword fallback (S1-S4),
  relative time words on the desk (T1-T2), requirements 11/19/23/24, speech answers and tag list, the
  score plan (tests.md), the player's side and release together (prerequisites.md 5). Chronicle 2.0 /
  later ideas are in ideas.md. **Next session: build the world clock** (prerequisites.md section 1).

