"""AI occupational-exposure dataset adapter (DVI-004).

Sources the F pillar's "how exposed is this kind of work" input from published academic
measures rather than from our own opinion:

* **AIOE** (Felten, Raj & Seamans) — AI Occupational Exposure by SOC occupation.
* **Eloundou et al., "GPTs are GPTs"** — task-level LLM exposure, aggregated to SOC.
* **ILO** — generative-AI occupational exposure on the ISCO-08 scheme (non-US coverage).

Which datasets to ingest, their pinned versions, and where to get them live in the factor
config under `exposure.datasets`. No URL is hard-coded here on purpose: these are versioned
research artefacts whose download locations move, and silently fetching the wrong revision
of an exposure table would corrupt every score derived from it.
"""

from __future__ import annotations

from typing import Any

from disruption_index.config import FactorConfig, load_factor
from disruption_index.ingest.base import Adapter, AdapterContext
from disruption_index.ingest.dataset import DatasetAdapter, DatasetConfigError, DatasetRelease
from disruption_index.ingest.registry import register

SOURCE = "ai_exposure"


class AiExposureAdapter(DatasetAdapter):
    source = SOURCE


def releases_from(factor: FactorConfig) -> list[DatasetRelease]:
    blocks: dict[str, Any] = dict(factor.exposure.get("datasets") or {})
    if not blocks:
        raise DatasetConfigError(
            f"{factor.name}: exposure.datasets is empty — declare at least one release "
            "(aioe / eloundou / ilo) with a pinned version and a url or path"
        )
    return [DatasetRelease.from_config(name, block or {}) for name, block in sorted(blocks.items())]


@register(SOURCE)
def _factory(ctx: AdapterContext) -> Adapter:
    factor = (
        ctx.factor
        if isinstance(ctx.factor, FactorConfig)
        else load_factor("ai_screen_work", ctx.config_dir)
    )
    return AiExposureAdapter(
        releases_from(factor), user_agent=ctx.user_agent, cache_dir=ctx.cache_dir
    )
