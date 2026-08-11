"""Stage 5a — validation, drift, provenance (DVI-015).

Validation *gates* publication. If the schema is wrong, the data is stale, or a score
cannot be traced to a source, the run stops before it overwrites a good index (§8, §10) —
a stale-but-correct index beats a fresh-but-wrong one, because the wrong one is what gets
read and acted on.

Three families of check:

* **schema / range / non-null** — the shape of what each stage produced. `V` outside
  0-100 or a pillar outside 0-1 is a bug, not a finding.
* **freshness** — fundamentals no older than the filing period they claim, prices no
  staler than a few sessions. Silence from a source looks exactly like stability until
  you check the clock.
* **provenance** — every published score names the accessions or dataset versions behind
  it. A number nobody can walk back to a filing is not evidence.

Plus **drift**: a company's pillar moving sharply between runs may be real, but it is at
least worth a look. Drift never blocks publication on its own — it is a `warn`, because a
thesis playing out fast is exactly what we are hunting for, and blocking on it would
suppress the signal.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from disruption_index.config import PILLARS

log = logging.getLogger(__name__)

DEFAULT_MAX_FUNDAMENTALS_AGE_DAYS = 200  # a quarter plus filing lag
DEFAULT_MAX_PRICE_AGE_DAYS = 7
DEFAULT_DRIFT_THRESHOLD = 0.25  # absolute pillar move between runs


@dataclass(frozen=True, slots=True)
class Finding:
    check: str
    severity: str
    """`error` blocks publication; `warn` is recorded and does not."""
    message: str
    subject: str = ""
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ValidationReport:
    factor: str
    as_of: str
    findings: tuple[Finding, ...] = ()

    @property
    def errors(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "error")

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "warn")

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "factor": self.factor,
            "as_of": self.as_of,
            "ok": self.ok,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "findings": [
                {
                    "check": f.check,
                    "severity": f.severity,
                    "subject": f.subject,
                    "message": f.message,
                    "detail": f.detail,
                }
                for f in self.findings
            ],
        }


# ------------------------------------------------------------------------ schema


SCORE_REQUIRED = ("ticker", "pillars", "pillar_status", "weights", "status")


def check_schema(scores: Sequence[Mapping[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    if not scores:
        return [Finding("schema", "error", "no scored rows to validate")]

    for row in scores:
        ticker = str(row.get("ticker", "?"))
        missing = [key for key in SCORE_REQUIRED if key not in row]
        if missing:
            findings.append(Finding("schema", "error", f"missing fields {missing}", subject=ticker))
            continue
        pillars = row.get("pillars") or {}
        if set(pillars) != set(PILLARS):
            findings.append(
                Finding(
                    "schema",
                    "error",
                    f"pillar set is {sorted(pillars)}, expected {sorted(PILLARS)}",
                    subject=ticker,
                )
            )
    return findings


def check_ranges(scores: Sequence[Mapping[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    for row in scores:
        ticker = str(row.get("ticker", "?"))
        value = row.get("V")
        if value is not None and not 0.0 <= float(value) <= 100.0:
            findings.append(Finding("range", "error", f"V={value} outside 0-100", subject=ticker))
        for pillar, pillar_value in (row.get("pillars") or {}).items():
            if pillar_value is not None and not 0.0 <= float(pillar_value) <= 1.0:
                findings.append(
                    Finding(
                        "range",
                        "error",
                        f"{pillar}={pillar_value} outside 0-1",
                        subject=ticker,
                    )
                )
        # A scored company with a null pillar means the compositor let something through.
        if value is not None and any(v is None for v in (row.get("pillars") or {}).values()):
            findings.append(
                Finding("range", "error", "V present with a null pillar", subject=ticker)
            )
    return findings


# --------------------------------------------------------------------- freshness


def check_freshness(
    fundamentals: Sequence[Mapping[str, Any]],
    prices: Sequence[Mapping[str, Any]],
    *,
    as_of: date,
    max_fundamentals_age_days: int = DEFAULT_MAX_FUNDAMENTALS_AGE_DAYS,
    max_price_age_days: int = DEFAULT_MAX_PRICE_AGE_DAYS,
) -> list[Finding]:
    findings: list[Finding] = []

    newest_by_ticker: dict[str, str] = {}
    for row in fundamentals:
        ticker = str(row.get("ticker", ""))
        filed = str(row.get("filed", ""))
        if ticker and filed > newest_by_ticker.get(ticker, ""):
            newest_by_ticker[ticker] = filed
    for ticker, filed in sorted(newest_by_ticker.items()):
        age = _age_days(filed, as_of)
        if age is not None and age > max_fundamentals_age_days:
            findings.append(
                Finding(
                    "freshness",
                    "error",
                    f"newest fundamentals filing is {age} days old",
                    subject=ticker,
                    detail={"filed": filed, "limit_days": max_fundamentals_age_days},
                )
            )

    latest_bar: dict[str, str] = {}
    for row in prices:
        ticker = str(row.get("ticker", ""))
        day = str(row.get("date", ""))
        if ticker and day > latest_bar.get(ticker, ""):
            latest_bar[ticker] = day
    for ticker, day in sorted(latest_bar.items()):
        age = _age_days(day, as_of)
        if age is not None and age > max_price_age_days:
            findings.append(
                Finding(
                    "freshness",
                    "warn",
                    f"latest price bar is {age} days old",
                    subject=ticker,
                    detail={"last_bar": day, "limit_days": max_price_age_days},
                )
            )
    return findings


def _age_days(stamp: str, as_of: date) -> int | None:
    try:
        return (as_of - date.fromisoformat(stamp[:10])).days
    except ValueError:
        return None


# -------------------------------------------------------------------- provenance


def check_provenance(published: Sequence[Mapping[str, Any]]) -> list[Finding]:
    """Every published score must name a source. No source, no publication."""
    findings: list[Finding] = []
    for row in published:
        ticker = str(row.get("ticker", "?"))
        provenance = row.get("provenance") or {}
        accessions = provenance.get("accessions") or []
        versions = provenance.get("exposure_versions") or {}
        if row.get("V") is not None and not accessions and not versions:
            findings.append(
                Finding(
                    "provenance",
                    "error",
                    "scored row traces to no accession or dataset version",
                    subject=ticker,
                )
            )
        if not row.get("observable"):
            findings.append(
                Finding("provenance", "error", "published row has no observable", subject=ticker)
            )
    return findings


# ------------------------------------------------------------------------- drift


def check_drift(
    current: Sequence[Mapping[str, Any]],
    previous: Sequence[Mapping[str, Any]],
    *,
    threshold: float = DEFAULT_DRIFT_THRESHOLD,
) -> list[Finding]:
    """Large unexplained pillar moves between runs — flagged for review, never blocking.

    A thesis playing out quickly looks exactly like a data error at first glance. Blocking
    on drift would suppress precisely the signal this index exists to catch, so the run
    continues and a human gets told.
    """
    findings: list[Finding] = []
    before = {str(row.get("ticker")): row for row in previous}

    for row in current:
        ticker = str(row.get("ticker", "?"))
        old = before.get(ticker)
        if old is None:
            findings.append(Finding("drift", "warn", "new to the index", subject=ticker))
            continue
        for pillar in PILLARS:
            new_value = (row.get("pillars") or {}).get(pillar)
            old_value = (old.get("pillars") or {}).get(pillar)
            if new_value is None or old_value is None:
                if (new_value is None) != (old_value is None):
                    findings.append(
                        Finding(
                            "drift",
                            "warn",
                            f"{pillar} {'appeared' if old_value is None else 'disappeared'}",
                            subject=ticker,
                            detail={"previous": old_value, "current": new_value},
                        )
                    )
                continue
            move = abs(float(new_value) - float(old_value))
            if move > threshold:
                findings.append(
                    Finding(
                        "drift",
                        "warn",
                        f"{pillar} moved {move:.3f} between runs",
                        subject=ticker,
                        detail={
                            "previous": old_value,
                            "current": new_value,
                            "threshold": threshold,
                        },
                    )
                )
    return findings


def collect(*groups: Iterable[Finding]) -> tuple[Finding, ...]:
    return tuple(finding for group in groups for finding in group)
