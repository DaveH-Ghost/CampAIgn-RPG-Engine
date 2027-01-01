# Baseline: Affinity 2.0 on the memory score (Dec 29 2026)

`test_scenarios/chronicle_score.py --memory affinity_2 --runs 3`, DeepSeek Flash on OpenRouter.
Report: `test_scenarios/chronicle_results/score_affinity_2_*.md` (re-scored after two answer-word fixes:
"twenty-seven" in words, and "hadn't" as a way to say no). Cost: about $0.19 for all 3 runs.

| Scene | Run 1 | Run 2 | Run 3 | All |
|---|---|---|---|---|
| puzzle | 6/6 | 6/6 | 5/6 | 17/18 (94%) |
| cafe | 2/4 | 3/4 | 2/4 | 7/12 (58%) |
| midway | 22/24 | 22/24 | 20/24 | 64/72 (89%) |

**Score: 88/102 = 86.3%.** Chronicle's target: 95-98%.

## What the misses are

| Kind | Count | Examples |
|---|---|---|
| Order (which came first / last) | 5 | Café: the Japanese "after our espresso talk" question wrong all 3 runs (named Ben's table, the first one); "first table today" and "last table" mixed up once each |
| Mixed-up place or event | 3 | Puzzle: plates put into the crate room once. Midway: Juno said she ate noodles at the night market (noodles were that morning at home), twice in one run |
| Forgot a person fact | 1 | Pip on day 5: Tomas's usual became "black coffee and fries" (the matcha latte was said once on day 2) |
| Went along with a made-up event | 3 | Praxis asked Marco about "his argument with Ottilie" instead of saying it never happened (3 of 6 asks) |
| Didn't answer (test problem, not memory) | 2 | Juno on race night answered the busy scene instead of the question ("one cookie down, three to go") |

Where Chronicle must win: **order** (2.0 has no time line) and **not going along with made-up events**.
2.0 is already strong on rooms and planted facts.

## Test problems to fix (with the Midway rework)

- Questions come as a "friend messages you on your wrist screen" line in the middle of a scene, and
  in a busy scene the character sometimes ignores it. Ask in a calmer way (for example after the
  scene, or from someone present), so a miss always means memory, not attention.
- A few "I don't know" answers half-accept the made-up event ("I wasn't there for that fire alarm")
  and still count as right. Fine for now; watch it.
- The Midway story is being reworked to Dave's original (rejected as a human first, comes back with
  ears and tail openly) with GM narration at each scene change. Re-run this baseline on the new
  Midway before scoring Chronicle.

## Midway reworked (Dec 29 2026, after this baseline)

The baseline above is on the **old** Midway. Midway now follows Dave's original story, so scores
from here on aren't comparable with it; re-run 2.0 when Chronicle has something to compare.
- Day 2: Juno asks for a job as herself and Ottilie turns her down (planted: "only hires Felari").
  Day 2 evening the package arrives at the door; day 3 she comes back wearing the ears and tail, openly.
- The ears and tail are RPG gear ("Fake Calico Cat Ears & Tail", armor slot, no armor value):
  everyone around sees "wearing Fake Calico Cat Ears & Tail". Juno can pick them up and put them
  on herself; day 3 makes sure she has them on.
- Every scene opens with a GM narration of what happened since the last one.
- Questions are asked with the character alone on a quiet bench, after a narration line.
- New questions: what Ottilie said the first time (Juno), why Ottilie turned her down (Praxis).
- Dry runs now use recent_turns memory, so they make no AI calls (checked: $0).
