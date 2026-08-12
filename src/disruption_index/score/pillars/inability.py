"""I pillar — Inability-to-Co-opt (DVI-011), the trapped-incumbent test.

Can the firm adopt the disruptor without eating its own P&L? Highest when the revenue
model *is* the automated task — billing by human headcount, per seat, per hour, per ticket.
Lowest when the firm can package the disruptor and charge more for it: that company is a
beneficiary, not a short, however AI-exposed its industry looks (CLAUDE.md #3).

This is the pillar most dependent on judgement, so v1 keeps a human in the loop (§5, §7.3):

* the machine proposes — trap vs resell language in the DVI-003 evidence corpus produces a
  *candidate*, never a score;
* a reviewer disposes — only a logged human decision becomes `I`. An unreviewed company
  carries `None` with `awaiting_human_review`, so it cannot quietly enter the index on a
  keyword count;
* the rationale is part of the record — who decided, when, on which filings, and why;
* changes are versioned. Reviews accumulate in a list; the newest wins and the previous
  decision stays readable as a diff, so nobody can silently re-score a name.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# Language that says "we bill for the human doing the task" vs "we sell the tool".
DEFAULT_TRAP_MARKERS = (
    "per seat",
    "seat-based",
    "per agent",
    "billable hour",
    "headcount",
    "full-time equivalent",
    "labor arbitrage",
    "staffing",
    "per ticket",
    "per transaction processed",
)
DEFAULT_RESELL_MARKERS = (
    "software license",
    "platform revenue",
    "subscription",
    "ai solutions we offer",
    "outcome-based pricing",
    "productivity tool",
    "resell",
    "saas",
)


@dataclass(frozen=True, slots=True)
class Review:
    ticker: str
    score: float
    rationale: str
    reviewer: str
    reviewed_at: str
    evidence: tuple[str, ...] = ()
    """Accession numbers the reviewer actually read."""


@dataclass(frozen=True, slots=True)
class Inability:
    value: float | None
    status: str
    inputs: dict[str, Any] = field(default_factory=dict)


def candidate_score(
    evidence: Sequence[Mapping[str, Any]],
    *,
    trap_markers: Sequence[str] = DEFAULT_TRAP_MARKERS,
    resell_markers: Sequence[str] = DEFAULT_RESELL_MARKERS,
) -> tuple[float | None, dict[str, Any]]:
    """A proposal for the reviewer, from business-model language. Never a score by itself."""
    trap_hits: list[str] = []
    resell_hits: list[str] = []
    for row in evidence:
        text = str(row.get("snippet") or "").lower()
        if not text:
            continue
        trap_hits += [m for m in trap_markers if m in text]
        resell_hits += [m for m in resell_markers if m in text]

    total = len(trap_hits) + len(resell_hits)
    audit = {
        "trap_hits": sorted(set(trap_hits)),
        "resell_hits": sorted(set(resell_hits)),
        "trap_mentions": len(trap_hits),
        "resell_mentions": len(resell_hits),
        "snippets_read": sum(1 for row in evidence if row.get("snippet")),
    }
    if not total:
        return None, audit
    # Trapped at 1.0, resell-capable at 0.0, mixed in between. A firm that talks about
    # licensing the disruptor is telling you it can charge for it.
    return round((len(trap_hits) - len(resell_hits)) / total / 2 + 0.5, 6), audit


def parse_reviews(payload: Any) -> dict[str, list[Review]]:
    """Reviews grouped by ticker, oldest first. The file is an append-only decision log."""
    rows = payload.get("reviews", []) if isinstance(payload, dict) else payload
    by_ticker: dict[str, list[Review]] = {}
    for row in rows or []:
        try:
            review = Review(
                ticker=str(row["ticker"]).upper(),
                score=float(row["score"]),
                rationale=str(row["rationale"]).strip(),
                reviewer=str(row["reviewer"]).strip(),
                reviewed_at=str(row["reviewed_at"]).strip(),
                evidence=tuple(str(a) for a in row.get("evidence", ())),
            )
        except (KeyError, TypeError, ValueError):
            log.warning("I: unusable review row skipped: %r", row)
            continue
        if not review.rationale or not review.reviewer:
            # An unexplained score is not reviewable, so it is not a review.
            log.warning("I: review for %s has no rationale/reviewer; ignored", review.ticker)
            continue
        by_ticker.setdefault(review.ticker, []).append(review)
    for reviews in by_ticker.values():
        reviews.sort(key=lambda r: r.reviewed_at)
    return by_ticker


def inability(
    ticker: str,
    evidence: Sequence[Mapping[str, Any]],
    reviews: Mapping[str, Sequence[Review]],
    *,
    config: Mapping[str, Any] | None = None,
) -> Inability:
    settings = dict(config or {})
    candidate, audit = candidate_score(
        evidence,
        trap_markers=tuple(settings.get("trap_markers") or DEFAULT_TRAP_MARKERS),
        resell_markers=tuple(settings.get("resell_markers") or DEFAULT_RESELL_MARKERS),
    )
    audit["candidate_score"] = candidate

    history = list(reviews.get(ticker, ()))
    if not history:
        # The machine's proposal is published for the reviewer, but it is not the score.
        return Inability(None, "awaiting_human_review", audit)

    current = history[-1]
    superseded = [
        {
            "score": r.score,
            "reviewer": r.reviewer,
            "reviewed_at": r.reviewed_at,
            "rationale": r.rationale,
        }
        for r in history[:-1]
    ]
    return Inability(
        round(current.score, 6),
        "human_reviewed",
        {
            **audit,
            "reviewer": current.reviewer,
            "reviewed_at": current.reviewed_at,
            "rationale": current.rationale,
            "evidence_accessions": list(current.evidence),
            "review_revisions": len(history) - 1,
            # Overrides are versioned diffs, not silent edits (§7.3).
            "superseded_reviews": superseded,
            "candidate_vs_review_delta": (
                None if candidate is None else round(current.score - candidate, 6)
            ),
        },
    )


def review_queue(
    ticker: str, evidence: Sequence[Mapping[str, Any]], result: Inability, *, limit: int = 5
) -> dict[str, Any]:
    """What a reviewer needs in one place: the proposal, and the passages behind it."""
    quoted = [row for row in evidence if row.get("snippet")][:limit]
    return {
        "ticker": ticker,
        "status": result.status,
        "candidate_score": result.inputs.get("candidate_score"),
        "trap_hits": result.inputs.get("trap_hits", []),
        "resell_hits": result.inputs.get("resell_hits", []),
        "evidence": [
            {
                "accession": row.get("accession"),
                "form": row.get("form"),
                "filed": row.get("filed"),
                "section": row.get("section"),
                "url": row.get("url"),
                "snippet": row.get("snippet"),
            }
            for row in quoted
        ],
    }
