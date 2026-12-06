# Self-improving MIS agent (sample)

Numbers come from code. The model writes commentary. Your edits teach it.

```
data/<client>/<period>.csv        source data (region,product,revenue,units)
clients/<client>/profile.md       currency, tone, audience, KPIs
clients/<client>/gotchas.md       known data quirks
clients/<client>/rules.md         APPROVED learned rules (loaded into every draft)
clients/<client>/proposals.json   candidate rules + the periods they appeared in
clients/<client>/history/<p>/     metrics.json, draft.md, final.md
global/rules.md                   rules for all clients
src/mis.py                        the agent (stdlib only)
.claude/skills/                   /mis-draft and /mis-reflect for Claude Code
```

## Monthly cycle

```bash
python3 src/mis.py draft   acme 2026-11   # validate -> metrics -> draft (never auto-sends)
# edit the draft, save what you send as clients/acme/history/2026-11/final.md
python3 src/mis.py reflect acme 2026-11   # your edits -> candidate rules
python3 src/mis.py promote acme           # gate: recurs 2+ periods AND passes regression check
python3 src/mis.py status  acme
```

`promote --approve 3` promotes candidate #3 immediately (still regression-checked).

## Pulling from the Power BI dataset behind your reports

Copy `clients/_template/source.powerbi.json` to `clients/<client>/source.json` and fill in
`workspace_id`, `dataset_id`, your DAX query (use `@YEAR` / `@MONTH` / `@PERIOD`) and the `columns` map.
Auth: `az login` (or set `POWERBI_TOKEN`); no passwords are stored. Each pull is saved to
`history/<period>/source_snapshot.csv` for audit. Without a `source.json`, the client reads `data/<client>/<period>.csv`
(e.g. a Power BI "Export data" file). The connector is tested against a mocked response only.

## Tests

`python3 tests/test_learning.py` runs the learn/update loop in a throwaway copy (25 checks):
one-offs are not learned, recurring edits are promoted, harmful rules are blocked even when approved,
reflect is idempotent, clients are isolated, validation blocks bad data, Power BI parsing works.

## Safeguards

- **Validation gate:** missing/negative/duplicate rows or a >40% total swing stop the run.
- **Number guard:** any figure in the draft not present in `metrics.json` is flagged (one auto-retry, then a warning banner).
- **Per-client isolation:** a run loads only that client's folder plus `global/`.
- **Promotion gate:** a rule must recur or be approved, then must not make re-drafts of the last 3 sent reports less similar to what you sent.
- **Auditable:** keep this folder in git; every learned rule is a diff you can revert.

## Modes

- `ANTHROPIC_API_KEY` set: drafting uses `claude-sonnet-5-5`, reflection `claude-haiku-5-5`
  (override with `MIS_DRAFT_MODEL`, `MIS_REFLECT_MODEL`). The client memory block is marked for prompt caching.
- No key: an offline simulator runs (it only understands "Omit section: X" rules). It tests the
  plumbing; it is not real learning. The API path has not been run against the live API in this sample.

## Adapting to real clients

1. Replace `data/` loading in `load_rows` / `compute_metrics` with your SQL/Snowflake/Excel source.
2. Copy `clients/acme` for each client and edit `profile.md`.
3. Next steps: monthly consolidation of `rules.md`, PDF/Excel output, a scheduled task per client.
