# DVI — Disruption Vulnerability Index

Factor-pluggable batch pipeline that ranks public companies structurally exposed to lose
from an external disruptive factor. v1 factor: `ai_screen_work`.
See [CLAUDE.md](CLAUDE.md) for the non-negotiables and `architecture.md` (Draft v0.2).

## Quickstart

```bash
uv sync
uv run pytest
uv run dvi sources
uv run dvi ingest --source fixture      # writes data/raw/fixture/, advances the cursor
uv run dvi ingest --source fixture      # no-op: nothing new behind the cursor
```

## Stage 1 — Ingest (DVI-001)

| Module | Role |
| --- | --- |
| [ingest/base.py](src/dvi/ingest/base.py) | `Adapter` ABC + `RawRecord`. The only interface a source implements. |
| [ingest/store.py](src/dvi/ingest/store.py) | Write-once, content-addressed raw store + append-only manifest. |
| [ingest/cursor.py](src/dvi/ingest/cursor.py) | Incremental high-water marks in `data/state/cursors/`. |
| [ingest/http.py](src/dvi/ingest/http.py) | Polite HTTP: descriptive UA, rate limit, retry/backoff, disk cache. |
| [ingest/runner.py](src/dvi/ingest/runner.py) | Fetch → filter stale → write → advance cursor → report. |
| [ingest/registry.py](src/dvi/ingest/registry.py) | Slug → adapter, so source choice is config, not code. |
| [ingest/fixture.py](src/dvi/ingest/fixture.py) | Reference adapter; the template for DVI-002..006. |

Writing a new adapter is one method:

```python
@register("sec_companyfacts")
class CompanyFactsAdapter(Adapter):
    source = "sec_companyfacts"

    def fetch(self, since=None):
        yield RawRecord(record_id=..., cursor=..., content=..., source_uri=...)
```

Everything else — de-duplication, idempotency, provenance, cursor persistence — is the
runner's job, so every source behaves identically on re-run.

### On-disk layout

```
data/raw/<source>/manifest.jsonl              one line per fetch event (URI + fetch time)
data/raw/<source>/blobs/<ab>/<sha256>.json    verbatim payload, read-only
data/state/cursors/<source>.json              high-water mark (safe to delete → replay)
data/cache/                                   HTTP cache; disposable
```

`data/raw/` is never mutated. A restatement is a new blob under the same `record_id`;
both versions stay auditable. Deleting a cursor replays a source onto the *same* blobs,
because blobs are named by their own sha256.
