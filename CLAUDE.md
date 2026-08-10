# DVI — Disruption Vulnerability Index

Factor-pluggable batch pipeline that ranks public companies whose **core business is
structurally exposed to lose** from an external disruptive factor.
v1 factor: `ai_screen_work` — generative/agentic AI vs. screen-based "digital-labor"
(call-center/BPO, back-office processing, staffing/outsourcing, transcription, basic
content/design production).

Source of truth: `architecture.md` (Draft v0.2).

## Non-negotiables

1. **Economic thesis first.** Vulnerability is defined by a written, falsifiable thesis.
   Data confirms and ranks; it does not discover. No statistical dredging.
2. **Every admitted company carries a falsifiable observable** — declining rev/employee,
   headcount cuts, contract churn, margin compression, AI-citing guidance cuts. The index
   is a set of falsifiable predictions, backtested over time.
3. **Target the structurally trapped incumbent.** Highest `I` when the revenue model *is*
   the automated task and the firm cannot resell the disruptor without eating its own P&L.
4. **Secular vs. transient discipline.** Durable capability trend counts; hype spikes are damped.
5. **Leading indicator = adoption / economic-impact evidence**, not capability headlines.

## Runtime shape

Locally-installed CLI (`console_scripts` entry point `dvi`), Python 3.12+, `uv sync`.
`dvi ingest|score|publish|backtest --factor <f>`. GitHub Actions invokes the same CLI on a
schedule — **no always-on server**.

Free-source-first (SEC EDGAR + academic exposure datasets). Paid APIs are *optional
accelerants* behind the same adapter interface — swapping a source is a config change,
never an engine change.

## Pipeline

`Ingest → Normalize → Score → Publish → Validate/Backtest`.
Each stage is independently runnable and idempotent, writing to a layered store:
`data/raw/` (immutable) → `data/interim/` → `data/processed/`.

## Conventions

- `data/raw/` is **write-once**. Nothing downstream mutates it; blobs are content-addressed
  and every fetch is recorded in an append-only manifest (source + URI + fetch time).
- Cursors live in `data/state/`, never in `data/raw/`.
- Re-running a stage with unchanged inputs must be a no-op.
