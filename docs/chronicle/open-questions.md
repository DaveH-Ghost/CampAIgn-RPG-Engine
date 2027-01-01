# Open questions for Dave

1. **Which of the 25 carried-over requirements stay?** (11, 19, 23, 24 settled Dec 29; the rest still to re-confirm) (`requirements.md`) In particular: the debug **Answered Jan 1:** 11 and 24 stay; Claude reviewed the rest (`requirements.md`: 10 changed, 17 deferred, 4 linked to R6).
   view (11) and GM fixes (24) need a new memory window in Studio, since the old one was removed.
2. **Are the scenes and pass marks in `tests.md` the right ones?** Anything missing that matters in **Answered Jan 1:** yes; add more when we find gaps (we don't know what we don't know yet).
   your games?
3. **What counts as passing?** 95% on every scene, or 95% overall? **Answered Jan 1:** 95% on **every** scene, counting only failures the memory module causes (not the test itself); loosen a test if it gives false failures.
4. **World clock:** does it pause while the GM sets up a scene? **Answered Jan 1:** the clock only moves when a character takes a second turn (the repeat rule, already built). The GM sets up a scene without running characters, so there are no "GM setup memories".
5. **Speech:** answered Dec 29 (see `prerequisites.md` section 2). Listening range: same area
   (Dave; whisper later). Tag list approved.
6. **Old saves:** should a 2.0 character switching to Chronicle keep its scores and notes? **Answered Jan 1:** no. Affinity 2.0 and Chronicle are separate; a user copies what they want across (requirement 10).

7. **Relationship update for short visits and big moments** (found Dec 30, prom test): Daniel was in **Answered Jan 1:** a character runs any pending relationship update when it goes inactive (R6).
   the scene about 4 turns, picked a prom date and left, and his scores never changed, because the
   update only runs on its round counter (R2/M1). Should a character get an update when they leave
   the scene, or after a big moment, instead of waiting for the counter? (Affinity 2.0 has the same
   gap; it's released, so no change there.)

8. **Attention through a go-between** (found Dec 31, tavern test): attention is between two people **Done Dec 31 (engine):** a line reaches attentive people only if they're also linked to someone it's said to; group links last 1 round.
   and doesn't pass along, but each side hears everything the other says. So when a waitress serves
   table 1 and then table 2, table 2 hears her half of her talk with table 1 (and table 1 hears her
   half with table 2) for up to 3 rounds. Dave sees this as an issue. Options to weigh later: she
   hears them but they don't hear her lines to others; attention only covers lines said to the
   people you're linked with; or a shorter window for overhearing.

9. **"everyone" is rarely used** (found Dec 31): after shout became "everyone" in `to` (say) and in an
   emote's target, a 180-turn trial had no room-wide lines at all; Mira's "Evening, all!" went to 4 of 9
   people. The "only for something the whole room should hear" wording stops misuse but may discourage
   real use. Dave: it needs encouraging somehow, later. **Done Jan 1:** inviting wording (2 right, 1 borderline, 2 wrong in two runs); names listed with "everyone" win. ~~Still open: emotes aimed at several people use target "everyone"~~ **Done Jan 1:** an emote target can be a list, like `to` (engine cbbd699). Tavern check (6 rounds): 1 list used; 4 two-person toasts went to "everyone", which may be on purpose (a toast is for the room to see); 1 `"Aldric and Wren"` text target isn't split. Dave: fine for now, change only if it becomes an issue.
