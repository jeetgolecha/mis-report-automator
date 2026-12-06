---
name: mis-draft
description: Draft a client's monthly MIS commentary. Use when asked to prepare, draft or generate an MIS report for a client and period (e.g. "draft acme 2026-11").
---

# MIS draft

1. Run `python3 src/mis.py draft <client> <period>`.
2. If validation fails, STOP. Show the errors to the user; never use `--force` unless they say so.
3. If the output warns about unverified numbers, show them and ask the user to check before sending.
4. Tell the user to edit the draft and save the version they send as
   `clients/<client>/history/<period>/final.md`. This is the learning signal. Remind them every time.

Never write or alter figures yourself. Numbers come only from `metrics.json`.
