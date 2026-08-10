# DVI — Disruption Vulnerability Index

Factor-pluggable batch pipeline that ranks public companies whose **core business is
structurally exposed to lose** from an external disruptive factor.
v1 factor: `ai_screen_work` — generative/agentic AI vs. screen-based "digital-labor"
(call-center/BPO, back-office processing, staffing/outsourcing, transcription, basic
content/design production).

Source of truth: `architecture.md` (Draft v0.2).

## Non-negotiables

1. **Economic thesis first.** Vulnerability is defined by a written, falsifiable thesis.
   Data confirms and ranks; it does not discover. No statistical dredging — if a company
   ranks high and no thesis explains why, the thesis is wrong or the company doesn't belong.
2. **Every admitted company carries a falsifiable observable** — declining rev/employee,
   headcount cuts, contract churn, margin compression, AI-citing guidance cuts. The index
   is a set of falsifiable predictions, backtested over time.
3. **Target the structurally trapped incumbent.** Highest `I` when the revenue model *is*
   the automated task and the firm cannot resell the disruptor without eating its own P&L.
   A firm that can package the disruptor and charge more is not a short; it's a beneficiary.
4. **Secular vs. transient discipline.** Durable capability trend counts; hype spikes are damped.
5. **Leading indicator = adoption / economic-impact evidence**, not capability headlines.
   A model benchmark is not evidence; a customer replacing 300 seats is.

## Pillars

Composite `V` is a weighted blend of four pillars; weights live in the factor config and
stay priors until the backtest earns better ones (DVI-016).

| Pillar | Name | Asks |
| --- | --- | --- |
| `F` | Factor severity | How hard does the disruptor hit *this kind of work*? Occupation-exposure × industry occupation-mix, decomposed into secular trend vs. transient hype. |
| `R` | Revenue-at-risk | What share of revenue *is* the automatable task? Segment-level, not company-level hand-waving. |
| `I` | Inability-to-co-opt | Can the firm resell the disruptor without cannibalising its own billing unit? Structural trap ⇒ high. Human-in-loop reviewed (DVI-011). |
| `X` | Financial fragility | Leverage, fixed-cost base, contract duration — how long can it absorb the hit? |

## Runtime shape

Locally-installed CLI (`console_scripts` entry point `dvi`), Python 3.12+, `uv sync`.
`dvi ingest|score|publish|backtest --factor <f>`. GitHub Actions invokes the same CLI on a
schedule — **no always-on server**.

Free-source-first (SEC EDGAR + academic exposure datasets). Paid APIs are *optional
accelerants* behind the same adapter interface — swapping a source is a change to a
factor config's `sources:` list, never an engine change.

## Pipeline

`Ingest → Normalize → Score → Publish → Validate/Backtest`, in
`src/disruption_index/{ingest,normalize,score,publish,validate}/`.
Each stage is independently runnable and idempotent, writing to a layered store:
`data/raw/` (immutable) → `data/interim/` → `data/processed/`.

## Conventions

- `data/raw/` is **write-once**. Blobs are content-addressed; every fetch is recorded in an
  append-only manifest (source URI + fetch time). Nothing downstream mutates it.
- Cursors live in `data/state/`, never in `data/raw/`. Deleting one replays a source onto
  identical blobs.
- Re-running any stage with unchanged inputs must be a no-op.
- **Never emit placeholder numbers.** Unknown pillars are `null` with a `status`, so
  absence looks like absence instead of a finding.
- Adapters fetch bytes and label them. Parsing, normalizing, and scoring live downstream —
  anything an adapter discards can never be re-derived.
- Tests: no live network. `httpx.MockTransport` + checked-in fixtures; every test is named
  after the guarantee it protects.
- Config, not code: universe in `config/universe.yaml`, factors in `config/factors/<f>.yaml`.

## Environment

`DVI_USER_AGENT="Name (email)"` — required by SEC EDGAR's fair-access policy; adapters
refuse to start without it rather than getting the IP blocked.

## Local gate

```bash
uv sync
uv run ruff check . && uv run mypy && uv run pytest -q
uv run dvi ingest --factor ai_screen_work --source fixture
uv run dvi score --factor ai_screen_work && uv run dvi publish --factor ai_screen_work
```
