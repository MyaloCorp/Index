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
uv run dvi validate --factor ai_screen_work   # the gate publish runs for you (exit 3 = refuse)
uv run dvi backtest --factor ai_screen_work
uv run dvi sources && uv run dvi factors      # what is registered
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
  score/      stage 3 — factor plugins + compositing engine; pillars land in DVI-009..013
  publish/    stage 4 — index builder + CSV/JSON/Parquet snapshots (DVI-014)
  validate/   stage 5 — schema/freshness/drift/provenance gate (DVI-015) + backtest (DVI-016)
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
| [ingest/dataset.py](src/disruption_index/ingest/dataset.py) | Pinned static dataset releases (shared by DVI-004/005). |
| [ingest/ai_exposure.py](src/disruption_index/ingest/ai_exposure.py) | DVI-004: AIOE / Eloundou / ILO exposure releases. |
| [normalize/exposure.py](src/disruption_index/normalize/exposure.py) | DVI-004: scores + within-dataset percentiles. |
| [ingest/bls_oes.py](src/disruption_index/ingest/bls_oes.py) | DVI-005: BLS OES industry-occupation matrix release. |
| [normalize/industry_mix.py](src/disruption_index/normalize/industry_mix.py) | DVI-005: industry → occupation weights + suppression report. |
| [ingest/prices.py](src/disruption_index/ingest/prices.py) | DVI-006: daily bars, Stooq free / Tiingo paid, one cursor per ticker. |
| [normalize/prices.py](src/disruption_index/normalize/prices.py) | DVI-006: bars → close-to-close returns + gap report. |
| [normalize/crosswalk.py](src/disruption_index/normalize/crosswalk.py) | DVI-007: CIK↔ticker↔SIC/NAICS↔SOC, fidelity tiers, unmatched report. |

## Stage 3 — Score

| Module | Role |
| --- | --- |
| [score/plugin.py](src/disruption_index/score/plugin.py) | DVI-008: `FactorPlugin` contract, registry, compositing + rank normalization. |
| [score/factors/ai_screen_work.py](src/disruption_index/score/factors/ai_screen_work.py) | The v1 factor — the only code that knows what `ai_screen_work` means. |
| [score/pillars/severity.py](src/disruption_index/score/pillars/severity.py) | DVI-009 `F`: exposure × mix, damped by secular-vs-transient. |
| [score/pillars/revenue_at_risk.py](src/disruption_index/score/pillars/revenue_at_risk.py) | DVI-010 `R`: exposed revenue share, sharpest tier wins. |
| [score/pillars/inability.py](src/disruption_index/score/pillars/inability.py) | DVI-011 `I`: trapped-incumbent test, human-in-loop. |
| [score/pillars/fragility.py](src/disruption_index/score/pillars/fragility.py) | DVI-012 `X`: compounding fragility, downside amplifier. |

Human input lives in `config/`, versioned like everything else: `reviews/<factor>_i.json`
(the I decision log), `segments/<factor>.json` (segment revenue), `disclosure/<factor>.json`
(customer concentration, contract duration). Each score run regenerates
`data/interim/<factor>/i_review_queue.json` with the candidate score and the passages behind it.

A new factor is a plugin module plus `config/factors/<name>.yaml`. Stages 2–5 never change.

## Stages 4–5 — Publish, Validate, Backtest

| Module | Role |
| --- | --- |
| [publish/index_builder.py](src/disruption_index/publish/index_builder.py) | DVI-014: ranked rows + evidence + provenance; the observable gate. |
| [publish/exporters.py](src/disruption_index/publish/exporters.py) | DVI-014: dated CSV / JSON / Parquet snapshots. |
| [validate/checks.py](src/disruption_index/validate/checks.py) | DVI-015: schema, range, freshness, provenance, drift. |
| [validate/backtest.py](src/disruption_index/validate/backtest.py) | DVI-016: cohort spread + observable status per name. |

`dvi publish` runs the validation gate first and exits 3 without touching the previous
snapshot if it fails. `dvi backtest` grades every consecutive pair of dated snapshots.

## Dashboard (optional)

[site/index.html](site/index.html) is a single static file: ranked table, click a row for
the F/R/I/X breakdown, evidence links, and the tracked observable. It reads
`index_latest.json` beside it — no backend, no build step, no external requests. Set the
repository variable `DVI_PAGES=true` to have [pages.yml](.github/workflows/pages.yml)
redeploy it after each successful refresh. `?data=index_2026-01-01.json` views an older
snapshot: what the index predicted then, not what it says now.

Locally: `cp data/processed/ai_screen_work/index_latest.json site/ && python -m http.server -d site`.

## Scheduling

[.github/workflows/refresh.yml](.github/workflows/refresh.yml) runs the same CLI on three
crons — daily (new filings + prices, re-score, no publish), weekly (full re-score + a dated
snapshot), quarterly (deep refresh + backtest) — plus manual dispatch for any mode or
factor. `DVI_USER_AGENT` is a repository *variable*; paid keys are Actions *secrets*. A
failed validation stops the run, leaves the last good index live, and opens an issue.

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
