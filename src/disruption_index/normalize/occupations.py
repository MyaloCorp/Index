"""Canonical occupation keys (DVI-004 → DVI-007).

Exposure datasets publish occupation codes in whichever dialect their authors used:
O*NET-SOC (`43-4051.00`), SOC with or without the hyphen (`43-4051`, `434051`), ISCO-08
(`2511`, sometimes zero-padded or trailing-dotted). The OES join and the crosswalk need
one key per scheme, so canonicalisation happens here, once, rather than in each parser.

Codes that don't match a known shape are returned unchanged and flagged. A silently
"fixed" code would join to the wrong occupation, which is worse than an unmatched row we
can see and correct.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Canonical families. Datasets name their scheme (soc_2018, onet_soc, isco_08); several
# schemes share a key family, which is what the join actually cares about.
SOC_SCHEMES = frozenset({"soc", "soc_2010", "soc_2018", "onet_soc", "onet"})
ISCO_SCHEMES = frozenset({"isco", "isco_08", "isco08", "isco_88"})

_SOC_FULL = re.compile(r"^(\d{2})-?(\d{4})(?:\.\d{2})?$")
_ISCO = re.compile(r"^(\d{1,4})(?:\.0+)?$")


@dataclass(frozen=True, slots=True)
class OccupationKey:
    code: str
    """Canonical code — `43-4051` for SOC families, `2511` for ISCO."""
    family: str
    """`soc`, `isco`, or `unknown` — the join key's namespace."""
    scheme: str
    """The dataset's own declared scheme, kept for provenance."""
    recognised: bool

    @property
    def join_key(self) -> str:
        return f"{self.family}:{self.code}"


def canonical(raw: str, scheme: str) -> OccupationKey:
    code = (raw or "").strip()
    normalized_scheme = (scheme or "").strip().lower()

    if normalized_scheme in SOC_SCHEMES:
        match = _SOC_FULL.match(code)
        if match:
            # O*NET's `.00` detail suffix is dropped: exposure is published per SOC
            # occupation, and keeping the suffix would fail every OES join.
            return OccupationKey(
                f"{match.group(1)}-{match.group(2)}", "soc", normalized_scheme, True
            )
        return OccupationKey(code, "soc", normalized_scheme, False)

    if normalized_scheme in ISCO_SCHEMES:
        match = _ISCO.match(code)
        if match:
            return OccupationKey(match.group(1), "isco", normalized_scheme, True)
        return OccupationKey(code, "isco", normalized_scheme, False)

    return OccupationKey(code, "unknown", normalized_scheme, False)
