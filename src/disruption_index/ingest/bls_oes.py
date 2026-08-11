"""BLS OES industry-occupation matrix adapter (DVI-005).

The bridge that carries occupation-level exposure onto industries, and from there onto
companies (§2, §4). Annual, free, and published as a single national industry-occupation
employment matrix.

Same release discipline as DVI-004: the year is pinned in config, because an OES vintage
change shifts every industry's occupation mix and therefore every F score derived from it.
"""

from __future__ import annotations

from disruption_index.config import FactorConfig, load_factor
from disruption_index.ingest.base import Adapter, AdapterContext
from disruption_index.ingest.dataset import DatasetAdapter, DatasetConfigError, DatasetRelease
from disruption_index.ingest.registry import register

SOURCE = "bls_oes"


class BlsOesAdapter(DatasetAdapter):
    source = SOURCE


def release_from(factor: FactorConfig) -> DatasetRelease:
    block = factor.exposure.get("industry_matrix") or {}
    if not isinstance(block, dict) or not block:
        raise DatasetConfigError(
            f"{factor.name}: exposure.industry_matrix is not configured — pin the OES "
            "release year and give a url or a vendored path"
        )
    return DatasetRelease.from_config(SOURCE, block)


@register(SOURCE)
def _factory(ctx: AdapterContext) -> Adapter:
    factor = (
        ctx.factor
        if isinstance(ctx.factor, FactorConfig)
        else load_factor("ai_screen_work", ctx.config_dir)
    )
    return BlsOesAdapter([release_from(factor)], user_agent=ctx.user_agent, cache_dir=ctx.cache_dir)
