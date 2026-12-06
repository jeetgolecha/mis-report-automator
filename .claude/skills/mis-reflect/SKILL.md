---
name: mis-reflect
description: Learn from the analyst's edits to an MIS draft. Use after final.md has been saved for a client and period, or when asked to "reflect", "learn from edits" or "promote rules".
---

# MIS reflect and promote

1. Run `python3 src/mis.py reflect <client> <period>` to turn draft-vs-final edits into candidate rules.
2. Run `python3 src/mis.py promote <client>`. Rules are promoted only if they recurred in 2+ periods
   (or the user approves them with `--approve <id>`) AND the regression check does not make
   re-drafts of past sent reports less similar to what was actually sent.
3. Show the user `python3 src/mis.py status <client>`: what was promoted, blocked, or is still waiting.
4. Never edit `rules.md` by hand to add a rule the user has not approved.
