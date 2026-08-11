# DVI — Disruption Vulnerability Index

Factor-pluggable batch pipeline that ranks public companies structurally exposed to lose
from an external disruptive factor. v1 factor: `ai_screen_work`.
Non-negotiables and pillar definitions: [CLAUDE.md](CLAUDE.md). Design: `architecture.md` (Draft v0.2).

## Quickstart

```bash
uv sync                                   # puts `dvi` on PATH (editable)
make check                                # ruff + mypy + pytest
uv run dvi ingest   --factor ai_screen_work
uv run dvi score    --factor ai_screen_work
uv run dvi publish  --factor ai_screen_work   # -> data/processed/ai_screen_work/index_<date>.{csv,json}
uv run dvi backtest --factor ai_screen_work
```

Live SEC sources need a contact address, per EDGAR's fair-access rules:

```bash
export DVI_USER_AGENT="Your Name (you@example.com)"
uv run dvi ingest --factor ai_screen_work                    # all configured sources
uv run dvi ingest --factor ai_screen_work --source fixture   # offline only
```

On OneDrive-synced checkouts, `export UV_LINK_MODE=copy` avoids uv hardlink errors.

## Layout

```
src/disruption_index/
  ingest/     stage 1 — adapters, immutable raw store, cursors, polite HTTP
  normalize/  stage 2 — entity resolution (DVI-007); today: an index of what landed
  score/      stage 3 — pillars F/R/I/X (DVI-008..013); today: null-scored stubs
  publish/    stage 4 — dated index snapshots (DVI-014)
  validate/   stage 5 — validation + thesis backtest (DVI-015/016)
config/
  universe.yaml            candidate companies + filters; each names its core_task
  factors/<factor>.yaml    thesis, falsification condition, sources, pillar weights, evidence queries
data/                      raw/ (immutable) -> interim/ -> processed/; state/ holds cursors; gitignored
```

## Stage 1 — Ingest

| Module | Role |
| --- | --- |
| [ingest/base.py](src/disruption_index/ingest/base.py) | `Adapter` ABC + `RawRecord`. A source implements one method. |
| [ingest/store.py](src/disruption_index/ingest/store.py) | Write-once, content-addressed blobs + append-only manifest. |
| [ingest/cursor.py](src/disruption_index/ingest/cursor.py) | Incremental high-water marks in `data/state/cursors/`. |
| [ingest/http.py](src/disruption_index/ingest/http.py) | Polite HTTP: descriptive UA, rate limit, backoff, disk cache. |
| [ingest/runner.py](src/disruption_index/ingest/runner.py) | Fetch → filter stale → write → advance cursor → report. |
| [ingest/registry.py](src/disruption_index/ingest/registry.py) | Slug → adapter, so source choice is config, not code. |
| [ingest/sec_companyfacts.py](src/disruption_index/ingest/sec_companyfacts.py) | DVI-002: EDGAR XBRL fundamentals, one cursor per CIK. |
| [normalize/fundamentals.py](src/disruption_index/normalize/fundamentals.py) | DVI-002: tag-mapped extraction + coverage report. |
| [ingest/sec_fulltext.py](src/disruption_index/ingest/sec_fulltext.py) | DVI-003: EDGAR full-text search + matched documents. |
| [normalize/evidence.py](src/disruption_index/normalize/evidence.py) | DVI-003: citable snippets with section + accession + URL. |

Writing an adapter is one method:

```python
@register("sec_companyfacts")
class CompanyFactsAdapter(Adapter):
    source = "sec_companyfacts"

    def fetch(self, since=None):
        yield RawRecord(record_id=..., cursor=..., content=..., source_uri=...)
```

De-duplication, idempotency, provenance, and cursor persistence belong to the runner, so
every source behaves identically on re-run. `data/raw/` is never mutated: a restatement is
a new blob under the same `record_id`, and deleting a cursor replays onto the same blobs.
