"""v1 factor: generative/agentic AI vs. screen-based digital labor (DVI-008).

This is the only file in the pipeline that knows what `ai_screen_work` *means*. It reports
which inputs each company actually has and returns every pillar as pending until
DVI-009..012 implement them — an honest skeleton beats four invented numbers, and the
`inputs` it records are exactly what those issues will compute from.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from disruption_index.config import Company, FactorConfig
from disruption_index.score.pillars.fragility import fragility
from disruption_index.score.pillars.inability import inability, parse_reviews, review_queue
from disruption_index.score.pillars.revenue_at_risk import revenue_at_risk
from disruption_index.score.pillars.severity import factor_severity
from disruption_index.score.plugin import (
    FactorPlugin,
    PillarResult,
    ScoreContext,
    register_factor,
)


class AiScreenWorkFactor(FactorPlugin):
    name = "ai_screen_work"

    def __init__(self, config: FactorConfig) -> None:
        self.config = config
        self.review_queue: list[dict[str, Any]] = []
        """Filled as pillars are computed; the engine writes it out for reviewers."""

    def pillars(self, company: Company, ctx: ScoreContext) -> Mapping[str, PillarResult]:
        mix = ctx.rows_for("company_occupation_mix", company.ticker)
        fundamentals = ctx.rows_for("fundamentals", company.ticker)
        evidence = ctx.rows_for("evidence", company.ticker)
        exposure = ctx.table("exposure")

        fidelity = mix[0]["fidelity"] if mix else None
        metrics = sorted({row["metric"] for row in fundamentals})

        return {
            # F: occupation exposure x this company's occupation mix, split into secular
            # trend vs. transient hype (DVI-009).
            "F": self._severity(mix, exposure, evidence, fidelity),
            # R: the share of revenue that *is* the automatable task. Company totals are
            # not segments, so this stays pending until segment data exists (DVI-010).
            "R": self._revenue_at_risk(company, ctx, mix, exposure, metrics),
            # I: can the firm resell the disruptor without eating its own billing unit?
            # Human-in-loop reviewed against the evidence corpus (DVI-011).
            "I": self._inability(company, ctx, evidence),
            # X: how long the balance sheet absorbs the hit (DVI-012).
            "X": self._fragility(company, ctx, fundamentals, metrics),
        }

    def _severity(
        self,
        mix: list[dict[str, Any]],
        exposure: list[dict[str, Any]],
        evidence: list[dict[str, Any]],
        fidelity: str | None,
    ) -> PillarResult:
        """F: occupation exposure x this company's mix, discounted secular-vs-transient."""
        settings = {
            "dataset": self.config.exposure.get("primary", ""),
            **(self.config.pillars.get("secular_vs_transient") or {}),
            **(self.config.pillars.get("severity") or {}),
        }
        if self.config.evidence.get("signal_classes"):
            settings["signal_classes"] = self.config.evidence["signal_classes"]
        result = factor_severity(mix, exposure, evidence, config=settings)
        return PillarResult(
            result.value,
            result.status,
            inputs={**result.inputs, "occupation_mix_rows": len(mix), "fidelity": fidelity},
        )

    def _revenue_at_risk(
        self,
        company: Company,
        ctx: ScoreContext,
        mix: list[dict[str, Any]],
        exposure: list[dict[str, Any]],
        metrics: list[str],
    ) -> PillarResult:
        """R: the share of revenue that *is* the automatable task, sharpest tier first."""
        settings = {
            "dataset": self.config.exposure.get("primary", ""),
            **(self.config.pillars.get("revenue_at_risk") or {}),
        }
        result = revenue_at_risk(
            mix,
            exposure,
            segments=ctx.segments_for(company.ticker),
            config=settings,
        )
        return PillarResult(
            result.value,
            result.status,
            inputs={
                **result.inputs,
                "metrics_available": metrics,
                "core_task": company.core_task,
            },
        )

    def _inability(
        self, company: Company, ctx: ScoreContext, evidence: list[dict[str, Any]]
    ) -> PillarResult:
        """I: the trapped-incumbent test. Machine proposes, a logged human decides."""
        if not evidence:
            return PillarResult(None, "no_evidence_corpus", inputs={"segment": company.segment})
        result = inability(
            company.ticker,
            evidence,
            parse_reviews(ctx.reviews()),
            config=self.config.pillars.get("inability") or {},
        )
        self.review_queue.append(review_queue(company.ticker, evidence, result))
        return PillarResult(
            result.value,
            result.status,
            inputs={**result.inputs, "segment": company.segment},
        )

    def _fragility(
        self,
        company: Company,
        ctx: ScoreContext,
        fundamentals: list[dict[str, Any]],
        metrics: list[str],
    ) -> PillarResult:
        """X: how hard the revenue hit lands, compounded across fragilities."""
        result = fragility(
            fundamentals,
            disclosure=ctx.disclosure_for(company.ticker),
            config=self.config.pillars.get("fragility") or {},
        )
        return PillarResult(
            result.value, result.status, inputs={**result.inputs, "metrics_available": metrics}
        )

    def observable(self, company: Company, ctx: ScoreContext) -> str | None:
        """Pick the observable this company can actually be falsified on, today.

        Revenue-per-employee needs both series; without them we say so rather than
        promising a test we cannot run.
        """
        metrics = {row["metric"] for row in ctx.rows_for("fundamentals", company.ticker)}
        if {"revenue", "employees"} <= metrics:
            return "revenue_per_employee_decline"
        if "employees" in metrics:
            return "headcount_reduction"
        if "gross_profit" in metrics or "operating_income" in metrics:
            return "gross_margin_compression"
        return None


@register_factor("ai_screen_work")
def _factory(config: FactorConfig) -> FactorPlugin:
    return AiScreenWorkFactor(config)
