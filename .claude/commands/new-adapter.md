---
description: Scaffold a new ingest adapter behind the DVI-001 interface
argument-hint: <source_slug> <what it fetches>
---

Add an ingest adapter for: $ARGUMENTS

Rules:

- Subclass `Adapter` in `src/disruption_index/ingest/<slug>.py`, `@register("<slug>")`,
  implement only `fetch(since)`. De-dup, cursor persistence, and provenance belong to the
  runner — do not reimplement them.
- Return bytes **verbatim**. No parsing, filtering, or reshaping before `data/raw/`.
- Pick a cursor that sorts lexicographically in fetch order and say why in a comment.
- Network access goes through `PoliteClient` with a descriptive User-Agent.
- Tests use `httpx.MockTransport` + a checked-in fixture payload. No live network in tests.
- Missing or renamed upstream fields must log and degrade, never crash the run.
- Add the slug to the relevant factor config's `sources:` list, not to engine code.
